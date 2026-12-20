"""The personalization settings endpoint: `POST /api/v2/personalization/settings`.

This is the access-control surface of personalization, so the rules are few and strict:

- The user id comes only from the signed token in the JSON body field `userId` (through
  `IdentitySerializerMixin` and `authenticate_request`). No header, path or other body field names a
  user; `personalizationSubject`, `user_id`, `revision` and every other unknown field are ignored.
- A logged-out visitor (`anonId`) and a gate that is off (`PERSONALIZATION_ENABLED` off and no lab
  override) get 404. The lab-only actions (Run Now, testing switches, health) get 404 anywhere but on a
  lab deployment, so production never shows them, whatever the production switch says.
- Writes go through a fixed list of fields per action, validated here, never by echoing the body.
- Responses are never cached. The token is never logged; the three write actions that change what
  the assistant knows each log one audit line with a hash of the user id and no text.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from ...auth import AuthenticationError, UserTokenExpired, authenticate_request
from ...auth.auth_service import usable_token_secret
from ...serializers import IdentitySerializerMixin
from ...user_token_service import UserTokenError, decrypt_chatbot_user_identity
from . import config, gate, health, profile_edit, profile_job, profile_store, quota, tracing

logger = logging.getLogger("chat")
audit_logger = logging.getLogger("chat.personalization.audit")

NO_STORE = "no-store, private"

# The fixed reason codes a run row can hold: the Profile job (profile_job.py), its checks
# (checks.py) and chat-to-edit (profile_edit.py). `recentRuns` returns a reason only when it is one
# of these, so nothing else a row may hold ever reaches the page. A test keeps this list in step.
RUN_REASON_CODES = frozenset(
    {
        # profile_job.py
        profile_job.REVISION_MOVED,
        profile_job.PROFILE_OFF,
        profile_job.VALID_EMPTY,
        profile_job.RETRY_SUCCEEDED,
        profile_job.TRIMMED_TO_FIT,
        profile_job.VALIDATION_FAILED_KEPT_CURRENT,
        profile_job.NEVER_STORE_REJECTED,
        profile_job.NO_PROMPTS,
        "over_limit",
        # checks.py
        "empty_section",
        "duplicate_heading",
        "never_store_terms",
        "never_store_model",
        "never_store_unparseable",
        "dynamic_cap",
        "words",
        # profile_edit.py (its REASONS keys, including retired ones still in old rows)
        *profile_edit.REASONS,
        "never_store",
        "hide_sources",
        "profile_off",
        "empty",
        "bad_reply",
        "changed",
        "busy",
        "applied",
        "model_refused",
    }
)
# profile_job.py records an unexpected exception as `error:<exception class name>`.
_ERROR_REASON = re.compile(r"error:[A-Za-z_][A-Za-z0-9_]{0,99}")


def _run_reason(reason: str | None) -> str | None:
    if reason and (reason in RUN_REASON_CODES or _ERROR_REASON.fullmatch(reason)):
        return reason
    return None


ACTIONS = (
    "get",
    "set_instructions",
    "toggle",
    "clear_profile",
    "edit_profile",
    "run_now",
    "set_testing",
    "health",
)
LAB_ONLY_ACTIONS = frozenset({"run_now", "set_testing", "health"})
RUN_KINDS = ("session",)  # one update job; the kind is kept for the Run Now clients


class SettingsRequestSerializer(IdentitySerializerMixin):
    """The envelope: who (token or anonId, exactly one) and what. Action fields are checked per
    action below; anything else in the body is not read."""

    action = serializers.ChoiceField(choices=ACTIONS)


def _respond(data, code=status.HTTP_200_OK):
    response = Response(data, status=code)
    response["Cache-Control"] = NO_STORE
    return response


def _not_found():
    return _respond({"error": "not_found"}, status.HTTP_404_NOT_FOUND)


def _bad_request(error="bad_request", **extra):
    return _respond({"error": error, **extra}, status.HTTP_400_BAD_REQUEST)


def _iso(value):
    return value.isoformat() if value else None


def _lab_diagnostics(user_id: str) -> dict:
    """Why did the Profile not update: the user's latest runs (no text) and the job's limits."""
    from ...models import LabJobLock, LabQuota, ProfileWriterRun

    cfg = config.get()
    now = timezone.now()
    hour = now.replace(minute=0, second=0, microsecond=0)
    runs = (
        ProfileWriterRun.objects.filter(user_id=user_id)
        .order_by("-started_at", "-id")
        .only("started_at", "trigger", "window", "status", "reason")[: cfg.recent_runs]
    )
    used = (
        LabQuota.objects.filter(scope="job", key=user_id, window_start=hour)
        .values_list("count", flat=True)
        .first()
    )
    lock = LabJobLock.objects.filter(user_id=user_id).first()
    stale_before = now - timedelta(seconds=cfg.lock_stale_seconds)
    return {
        "recentRuns": [
            {
                "startedAt": _iso(r.started_at),
                "trigger": r.trigger,
                "window": r.window,
                "status": r.status,
                "reason": _run_reason(r.reason),
            }
            for r in runs
        ],
        "jobState": {
            "hourUsed": used or 0,
            "hourLimit": cfg.job_per_hour,
            "lockHeld": bool(
                lock and lock.running and lock.started_at and lock.started_at > stale_before
            ),
        },
    }


def _state(user_id: str) -> dict:
    settings_ = profile_store.get_settings(user_id)
    sections = profile_store.get_sections(user_id)
    lab = gate.lab_enabled()
    state = {
        "instructions": {
            "text": settings_.instructions_text,
            "enabled": settings_.instructions_enabled,
            "updatedAt": _iso(settings_.instructions_updated_at),
            "maxLength": config.get().max_instructions,
        },
        "profile": {
            "text": profile_store.render_profile(sections),
            "sections": [{"heading": s.heading, "body": s.body, "kind": s.kind} for s in sections],
            "enabled": settings_.profile_enabled,
            "updatedAt": _iso(settings_.profile_updated_at),
            "updatedBy": settings_.profile_updated_by,
            "revision": settings_.profile_revision,
        },
        "labEnabled": lab,
    }
    if lab:  # the testing switches and diagnostics exist only on a lab deployment
        state["testing"] = {
            "showPlainResponse": settings_.show_plain_response,
            "updateEveryMessage": settings_.update_every_message,
            **_lab_diagnostics(user_id),
        }
    return state


def _audit(action: str, user_id: str) -> None:
    """One line: the action and a hash of the user id. Never the text."""
    audit_logger.info("personalization_audit action=%s user=%s", action, tracing.user_hash(user_id))


def _take_edit_quota(user_id: str) -> bool:
    now = timezone.now()
    hour = now.replace(minute=0, second=0, microsecond=0)
    day = hour.replace(hour=0)
    cfg = config.get()
    return quota.take_quotas(
        "edit", [(user_id, hour, cfg.edit_per_hour), (quota.ALL_KEY, day, cfg.edit_per_day)]
    )


def _is_str(value) -> bool:
    return isinstance(value, str)


def _is_bool(value) -> bool:
    return isinstance(value, bool)


def _handle(action: str, user_id: str, data: dict):
    if action == "get":
        return _respond(_state(user_id))

    if action == "set_instructions":
        text = data.get("text")
        if not _is_str(text):
            return _bad_request()
        text = text.strip()
        cfg = config.get()
        if len(text) > cfg.max_instructions:
            return _bad_request("too_long", max=cfg.max_instructions)
        if profile_store.set_instructions(user_id, text).changed:
            _audit(action, user_id)
        return _respond(_state(user_id))

    if action == "toggle":
        target, enabled = data.get("target"), data.get("enabled")
        if target not in profile_store.TARGETS or not _is_bool(enabled):
            return _bad_request()
        if profile_store.set_enabled(user_id, target, enabled).changed:
            _audit(action, user_id)
        return _respond(_state(user_id))

    if action == "clear_profile":
        profile_store.clear_profile(user_id)
        _audit(action, user_id)
        return _respond(_state(user_id))

    if action == "set_testing":
        fields = {}
        for wire, name in (
            ("showPlainResponse", "show_plain_response"),
            ("updateEveryMessage", "update_every_message"),
        ):
            if wire in data:
                if not _is_bool(data[wire]):
                    return _bad_request()
                fields[name] = data[wire]
        profile_store.set_testing(user_id, **fields)
        return _respond(_state(user_id))

    if action == "edit_profile":
        request_text = data.get("request")
        if not _is_str(request_text) or not request_text.strip():
            return _bad_request()
        request_text = request_text.strip()
        cfg = config.get()
        if len(request_text) > cfg.max_edit_request:
            return _bad_request("too_long", max=cfg.max_edit_request)
        if not _take_edit_quota(user_id):
            return _respond({"error": "quota"}, status.HTTP_429_TOO_MANY_REQUESTS)
        edit_status, reason = profile_edit.edit_profile(user_id, request_text)
        return _respond({**_state(user_id), "edit": {"status": edit_status, "reason": reason}})

    if action == "run_now":
        kind = data.get("kind")
        if kind not in RUN_KINDS:
            return _bad_request()
        result = profile_job.run_profile_job(user_id, "run_now")
        if result.status == "quota":
            return _respond({"error": "quota"}, status.HTTP_429_TOO_MANY_REQUESTS)
        return _respond(
            {**_state(user_id), "run": {"status": result.status, "reason": result.reason}}
        )

    if action == "health":
        return _respond(health.snapshot())

    return _bad_request()  # unreachable: the serializer limits the action


@api_view(["POST"])
def personalization_settings(request):
    # Gate first, before reading the body: with the gate off, the endpoint looks like it has no
    # such endpoint. A placeholder id is enough here; the real id is checked again below.
    if not gate.enabled_for("gate-probe"):
        return _not_found()

    data = request.data
    if not isinstance(data, dict):
        return _bad_request()
    envelope = SettingsRequestSerializer(data=data)
    if not envelope.is_valid():
        return _bad_request()
    action = envelope.validated_data["action"]

    if envelope.validated_data.get("anonId"):
        return _not_found()

    try:
        actor = authenticate_request(request, data, body_only=True)
    except UserTokenExpired:
        return _respond({"error": "userId_expired"}, status.HTTP_401_UNAUTHORIZED)
    except AuthenticationError:
        return _respond({"error": "invalid_userId"}, status.HTTP_401_UNAUTHORIZED)

    if actor.is_anonymous or not gate.enabled_for(actor.user_id):
        return _not_found()
    if action in LAB_ONLY_ACTIONS and not gate.lab_enabled():
        return _not_found()

    return _handle(action, actor.user_id, data)


# The `aud` claim of the token Sefaria mints, server to server, when an account is deleted. A chat
# token (no `aud`) is refused here, and this token is refused by every other endpoint.
ACCOUNT_DELETE_AUDIENCE = "la-account-delete"


@api_view(["POST"])
def personalization_delete(request):
    """`POST /api/v2/personalization/delete` with `{"userId": <token>}`: Sefaria deleted this
    account, so delete the user's personalization data (`profile_store.delete_user_data`).

    Not behind the gate: data written while personalization was on is deleted after it is turned
    off. The only id is the one in the token, which must carry `ACCOUNT_DELETE_AUDIENCE`; Sefaria
    mints it with the shared secret for the account being deleted. Idempotent: a repeat returns 200.
    The raw Sefaria id the token carries is cleared too (rows from before ids were hashed), in the
    same transaction."""
    data = request.data
    token = data.get("userId") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        return _bad_request()
    secret = usable_token_secret()
    if not secret:
        logger.error("personalization_delete refused: CHATBOT_USER_TOKEN_SECRET is not usable")
        return _respond({"error": "unavailable"}, status.HTTP_503_SERVICE_UNAVAILABLE)
    try:
        identity = decrypt_chatbot_user_identity(token, secret, audience=ACCOUNT_DELETE_AUDIENCE)
    except UserTokenError:  # expired included: a retry mints a new token
        return _respond({"error": "invalid_userId"}, status.HTTP_401_UNAUTHORIZED)

    # The hashed id always keeps the empty settings row (a chat sent later with an older token must
    # not start a new Profile); the raw id, which new rows never use, keeps one only if it has chats.
    deletions = [(identity.user_id, True)]
    if identity.sefaria_user_id and identity.sefaria_user_id != identity.user_id:
        deletions.append((identity.sefaria_user_id, False))
    totals: dict[str, int] = {}
    with transaction.atomic():
        for user_id, keep_marker in deletions:
            counts = profile_store.delete_user_data(user_id, keep_marker=keep_marker)
            for name, count in counts.items():
                totals[name] = totals.get(name, 0) + count
    audit_logger.info(
        "personalization_audit action=account_delete user=%s %s",
        tracing.user_hash(identity.user_id),
        " ".join(f"{name}={count}" for name, count in sorted(totals.items())),
    )
    return _respond({"deleted": True})
