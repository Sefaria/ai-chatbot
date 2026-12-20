"""All reads and writes of a user's Instructions, Profile sections and writer runs.

Every function takes the user id and touches only that user's rows. The id comes from the signed
token and nothing else (see `settings_api`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Exists, F, Max, OuterRef, Q, Subquery
from django.utils import timezone

from chat.models import (
    ChatMessage,
    ChatSession,
    LabJobLock,
    LabQuota,
    PersonalizationSettings,
    ProfileSection,
    ProfileWriterRun,
)

from . import config
from .quota import ALL_KEY, NIGHTLY_KEY

TARGETS = ("instructions", "profile")
# A turn still STARTED or RUNNING after this long is treated as abandoned: it neither blocks the
# watermark nor counts as a prompt.


@dataclass
class SectionData:
    key: str | None
    kind: str
    heading: str
    body: str
    origin: str
    last_supported_at: datetime
    position: int


@dataclass
class SettingsData:
    user_id: str
    instructions_text: str = ""
    instructions_enabled: bool = True
    instructions_updated_at: datetime | None = None
    profile_enabled: bool = True
    profile_updated_at: datetime | None = None
    profile_updated_by: str | None = None
    profile_revision: int = 0
    processed_through: datetime | None = None
    cleared_at: datetime | None = None
    last_run_at: datetime | None = None
    notice_pending: bool = False
    show_plain_response: bool = False
    update_every_message: bool = False
    # Not stored: whether the write that returned this object changed anything.
    changed: bool = False


@dataclass
class PromptRow:
    message_id: str
    session_id: str
    text: str
    server_timestamp: datetime


_SETTINGS_FIELDS = [f for f in SettingsData.__dataclass_fields__ if f not in ("user_id", "changed")]


def _settings_data(row: PersonalizationSettings, *, changed: bool = False) -> SettingsData:
    return SettingsData(
        user_id=row.user_id, changed=changed, **{f: getattr(row, f) for f in _SETTINGS_FIELDS}
    )


def _locked_row(user_id: str) -> PersonalizationSettings:
    """The user's settings row, created if missing, locked until the transaction ends."""
    PersonalizationSettings.objects.get_or_create(user_id=user_id)
    return PersonalizationSettings.objects.select_for_update().get(user_id=user_id)


def get_settings(user_id: str) -> SettingsData:
    """The user's settings; defaults when they have none yet. Reading creates nothing."""
    row = PersonalizationSettings.objects.filter(user_id=user_id).first()
    return _settings_data(row) if row else SettingsData(user_id=user_id)


def set_instructions(user_id: str, text: str) -> SettingsData:
    """Store the Instructions (stripped). The date moves only when the stored text changes; the
    result's `changed` says whether it did."""
    text = text.strip()
    if len(text) > config.get().max_instructions:
        raise ValueError("too_long")
    with transaction.atomic():
        row = _locked_row(user_id)
        if row.instructions_text == text:
            return _settings_data(row)
        row.instructions_text = text
        row.instructions_updated_at = timezone.now()
        row.save(update_fields=["instructions_text", "instructions_updated_at"])
        return _settings_data(row, changed=True)


def set_enabled(user_id: str, target: str, enabled: bool) -> SettingsData:
    if target not in TARGETS:
        raise ValueError("bad_target")
    with transaction.atomic():
        row = _locked_row(user_id)
        field = f"{target}_enabled"
        if getattr(row, field) == bool(enabled):
            return _settings_data(row)
        setattr(row, field, bool(enabled))
        update_fields = [field]
        if target == "instructions":
            row.instructions_updated_at = timezone.now()
            update_fields.append("instructions_updated_at")
        row.save(update_fields=update_fields)
        return _settings_data(row, changed=True)


def set_testing(
    user_id: str,
    *,
    show_plain_response: bool | None = None,
    update_every_message: bool | None = None,
) -> SettingsData:
    with transaction.atomic():
        row = _locked_row(user_id)
        changed = []
        if show_plain_response is not None:
            row.show_plain_response = bool(show_plain_response)
            changed.append("show_plain_response")
        if update_every_message is not None:
            row.update_every_message = bool(update_every_message)
            changed.append("update_every_message")
        if changed:
            row.save(update_fields=changed)
        return _settings_data(row)


def get_sections(user_id: str) -> list[SectionData]:
    return [
        SectionData(
            key=r.key,
            kind=r.kind,
            heading=r.heading,
            body=r.body,
            origin=r.origin,
            last_supported_at=r.last_supported_at,
            position=r.position,
        )
        for r in ProfileSection.objects.filter(user_id=user_id).order_by("position", "id")
    ]


def render_profile(sections: list[SectionData]) -> str:
    """`# Heading` and body blocks, in order, joined by a blank line."""
    return "\n\n".join(f"# {s.heading}\n{s.body}" for s in sections)


def replace_sections(
    user_id: str,
    base_revision: int,
    sections: list[SectionData],
    *,
    updated_by: str,
    processed_through: datetime | None,
    set_notice: bool,
) -> bool:
    """Replace the user's sections in one transaction. False, with nothing changed, when the
    Profile moved since `base_revision` was read."""
    with transaction.atomic():
        row = _locked_row(user_id)
        if row.profile_revision != base_revision:
            return False
        ProfileSection.objects.filter(user_id=user_id).delete()
        ProfileSection.objects.bulk_create(
            ProfileSection(
                user_id=user_id,
                kind=s.kind,
                key=s.key,
                heading=s.heading,
                body=s.body,
                origin=s.origin,
                last_supported_at=s.last_supported_at,
                position=i,
            )
            for i, s in enumerate(sections)
        )
        row.profile_revision += 1
        row.profile_updated_at = timezone.now()
        row.profile_updated_by = updated_by
        changed = ["profile_revision", "profile_updated_at", "profile_updated_by"]
        if processed_through is not None:
            row.processed_through = processed_through
            changed.append("processed_through")
        if set_notice:
            row.notice_pending = True
            changed.append("notice_pending")
        row.save(update_fields=changed)
        return True


def clear_profile(user_id: str) -> SettingsData:
    """Delete the sections and start over: later runs read only activity after this moment. The
    revision moves too, so a run already in flight cannot write the old Profile back."""
    with transaction.atomic():
        row = _locked_row(user_id)
        now = timezone.now()
        ProfileSection.objects.filter(user_id=user_id).delete()
        ProfileWriterRun.objects.filter(user_id=user_id).update(
            profile_before="", profile_after="", extraction=""
        )
        row.cleared_at = now
        row.processed_through = now
        row.profile_revision += 1
        row.profile_updated_at = now
        row.profile_updated_by = None
        row.notice_pending = False
        row.notice_message_id = ""
        row.save(
            update_fields=[
                "cleared_at",
                "processed_through",
                "profile_revision",
                "profile_updated_at",
                "profile_updated_by",
                "notice_pending",
                "notice_message_id",
            ]
        )
        return _settings_data(row)


def delete_user_data(user_id: str, *, keep_marker: bool = True) -> dict[str, int]:
    """Delete everything personalization holds for one user, for a deleted Sefaria account:
    Profile sections, run rows, quota counters and the job lock keyed to them, the notice flag kept
    on their messages, and the Instructions. Chats are not touched.

    The settings row is kept with no text and both switches off (`keep_marker`), or only when the
    user still has chats: the nightly update picks users from their chats and would otherwise write
    a new Profile from them, including from a chat sent later with a token issued before the
    deletion. Its revision moves on, so a job already running cannot write its Profile back.
    Idempotent: a second call finds nothing to delete. Returns the deleted row counts."""
    if not user_id or user_id in (ALL_KEY, NIGHTLY_KEY):
        raise ValueError("not a user id")
    with transaction.atomic():
        row = _locked_row(user_id)
        revision = row.profile_revision + 1
        counts = {
            "sections": ProfileSection.objects.filter(user_id=user_id).delete()[0],
            "runs": ProfileWriterRun.objects.filter(user_id=user_id).delete()[0],
            "quotas": LabQuota.objects.filter(key=user_id).delete()[0],
            "locks": LabJobLock.objects.filter(user_id=user_id).delete()[0],
            "notices": ChatMessage.objects.filter(
                user_id=user_id, personalization__isnull=False
            ).update(personalization=None),
        }
        if not keep_marker and not ChatMessage.objects.filter(user_id=user_id).exists():
            row.delete()
            return counts
        # Overwrite the row in place (every field back to its default) rather than delete it, so a
        # job waiting on this row's lock finds it and stops at the moved revision.
        now = timezone.now()
        PersonalizationSettings(
            pk=row.pk,
            user_id=user_id,
            instructions_enabled=False,
            profile_enabled=False,
            profile_revision=revision,
            processed_through=now,
            cleared_at=now,
            last_run_at=now,
        ).save(force_update=True)
    return counts


def take_notice(user_id: str, message_id: str | None = None) -> bool:
    """True once per pending notice. `message_id` (the user message of the turn) is remembered in
    the database so the recover path, possibly on another process, can repeat the notice."""
    return (
        PersonalizationSettings.objects.filter(user_id=user_id, notice_pending=True).update(
            notice_pending=False, notice_message_id=message_id or ""
        )
        > 0
    )


def notice_shown_for(user_id: str, message_id: str | None) -> bool:
    """Whether the turn of this user message consumed the notice."""
    if not message_id:
        return False
    return PersonalizationSettings.objects.filter(
        user_id=user_id, notice_message_id=message_id
    ).exists()


def mark_run(user_id: str, at: datetime) -> None:
    """Record that the nightly update completed a run for this user at `at`."""
    PersonalizationSettings.objects.get_or_create(user_id=user_id)
    PersonalizationSettings.objects.filter(user_id=user_id).update(last_run_at=at)


def refresh_support_dates(user_id: str, base_revision: int, dates: dict[str, datetime]) -> bool:
    """Move `last_supported_at` forward for sections (by heading) without touching their text,
    the revision or the notice. False, with nothing changed, when the Profile moved since
    `base_revision` was read."""
    with transaction.atomic():
        row = _locked_row(user_id)
        if row.profile_revision != base_revision:
            return False
        for heading, moment in dates.items():
            ProfileSection.objects.filter(
                user_id=user_id, heading=heading, last_supported_at__lt=moment
            ).update(last_supported_at=moment)
        return True


def unprocessed_user_prompts(
    user_id: str,
    since: datetime | None,
    until: datetime | None = None,
    newest: int | None = None,
) -> list[PromptRow]:
    """The user's own prompts after `since` (and up to `until`), oldest first. With `newest`, only
    the newest that many (still oldest first).

    Never earlier than the last Clear. Left out: prompts of hidden sessions (the plain arm of the
    dual display is stored with `is_deleted=True`) and of sessions the user deleted, and turns that
    failed, were cancelled or were refused by the guardrail. Only turns that completed are read.
    A blank processing state is how the chat pipeline first saves a user message (it marks the
    turn started a few queries later), so a blank counts as finished only when the message is
    older than `abandoned_turn_minutes` or its turn has a successful assistant response.
    The list stops before the earliest turn still unfinished (blank, started or running), so a
    watermark never passes it; such a turn older than `abandoned_turn_minutes` is
    abandoned and skipped.
    """
    cleared_at = (
        PersonalizationSettings.objects.filter(user_id=user_id)
        .values_list("cleared_at", flat=True)
        .first()
    )
    floor = max((t for t in (since, cleared_at) if t is not None), default=None)
    rows = ChatMessage.objects.filter(user_id=user_id, role=ChatMessage.Role.USER)
    if floor is not None:
        rows = rows.filter(server_timestamp__gt=floor)
    if until is not None:
        rows = rows.filter(server_timestamp__lte=until)
    hidden_sessions = ChatSession.objects.filter(user_id=user_id, is_deleted=True).values(
        "session_id"
    )
    recent = timezone.now() - timedelta(minutes=config.get().abandoned_turn_minutes)
    answered = ChatMessage.objects.filter(
        user_id=user_id,
        role=ChatMessage.Role.ASSISTANT,
        status=ChatMessage.Status.SUCCESS,
        turn_id=OuterRef("turn_id"),
    ).exclude(turn_id="")
    answered_by_link = Q(response_message__status=ChatMessage.Status.SUCCESS)
    rows = rows.annotate(has_answer=Exists(answered))
    unfinished = Q(
        processing_state__in=[
            ChatMessage.ProcessingState.STARTED,
            ChatMessage.ProcessingState.RUNNING,
        ],
        server_timestamp__gt=recent,
    ) | (
        Q(processing_state="", server_timestamp__gt=recent)
        & ~Q(has_answer=True)
        & ~answered_by_link
    )
    earliest_unfinished = (
        rows.exclude(session_id__in=hidden_sessions)
        .filter(unfinished)
        .order_by("server_timestamp")
        .values_list("server_timestamp", flat=True)
        .first()
    )
    if earliest_unfinished is not None:
        rows = rows.filter(server_timestamp__lt=earliest_unfinished)
    rows = rows.filter(
        Q(processing_state=ChatMessage.ProcessingState.COMPLETED)
        | Q(processing_state="", server_timestamp__lte=recent)
        | Q(processing_state="") & (Q(has_answer=True) | answered_by_link)
    )
    unanswered_turns = (
        ChatMessage.objects.filter(
            user_id=user_id,
            role=ChatMessage.Role.ASSISTANT,
            status__in=[ChatMessage.Status.FAILED, ChatMessage.Status.REFUSED],
        )
        .exclude(turn_id="")
        .values("turn_id")
    )
    rows = (
        rows.exclude(session_id__in=hidden_sessions)
        .exclude(
            processing_state__in=[
                ChatMessage.ProcessingState.FAILED,
                ChatMessage.ProcessingState.CANCELLED,
                ChatMessage.ProcessingState.CANCELLING,
            ]
        )
        .exclude(
            response_message__status__in=[ChatMessage.Status.FAILED, ChatMessage.Status.REFUSED]
        )
        .exclude(turn_id__in=unanswered_turns)
        .order_by("server_timestamp", "id")
    )
    if newest is not None:
        rows = rows.reverse()[:newest]
    found = [
        PromptRow(r.message_id, r.session_id, r.content, r.server_timestamp)
        for r in rows.only("message_id", "session_id", "content", "server_timestamp")
    ]
    return found[::-1] if newest is not None else found


def record_run(**fields) -> int:
    """Store one job run and return its id. `started_at` defaults to now."""
    fields.setdefault("started_at", timezone.now())
    return ProfileWriterRun.objects.create(**fields).id


_RUN_TEXT_FIELDS = ("extraction", "profile_before", "profile_after")


def last_run(user_id: str) -> dict | None:
    """The user's newest Profile run as status and cost (codes and numbers only), or None."""
    row = (
        ProfileWriterRun.objects.filter(user_id=user_id)
        .order_by("-started_at", "-id")
        .values("status", "cost_usd")
        .first()
    )
    if row is None:
        return None
    cost = row["cost_usd"]
    return {"status": row["status"], "cost_usd": float(cost) if cost is not None else None}


def record_run_guarded(*, expected_revision: int | None = None, **fields) -> int:
    """Store one run row, unless a Clear (or any other Profile change) happened since the run
    started: then every text field is blank, and status, reason, tokens and cost are kept. The
    check runs under the settings-row lock that `clear_profile` and `replace_sections` take, so a
    row cannot land with pre-Clear text after the Clear. `expected_revision` is the revision the
    Profile should have now (None: only a Clear since `started_at` counts)."""
    fields.setdefault("started_at", timezone.now())
    with transaction.atomic():
        row = _locked_row(fields["user_id"])
        cleared = row.cleared_at is not None and row.cleared_at > fields["started_at"]
        moved = expected_revision is not None and row.profile_revision != expected_revision
        if cleared or moved:
            for name in _RUN_TEXT_FIELDS:
                if name in fields:
                    fields[name] = ""
        return ProfileWriterRun.objects.create(**fields).id


def _watermarks():
    return PersonalizationSettings.objects.filter(user_id=OuterRef("user_id")).values(
        "processed_through"
    )[:1]


def users_active_since(since: datetime) -> list[str]:
    """Users with a user prompt after `since`."""
    rows = (
        ChatMessage.objects.filter(role=ChatMessage.Role.USER, server_timestamp__gt=since)
        .exclude(user_id="")
        .order_by()
        .values_list("user_id", flat=True)
        .distinct()
    )
    return sorted(set(rows))


def users_to_screen() -> list[str]:
    """Users who might be due for the nightly update (cheap; the caller screens the prompts): any
    user prompt after their `last_run_at` (all of them when never run), or Instructions changed or
    toggled after it. Only users whose Profile is on, or who have no settings row yet."""
    last_run = PersonalizationSettings.objects.filter(user_id=OuterRef("user_id")).values(
        "last_run_at"
    )[:1]
    prompted = (
        ChatMessage.objects.filter(role=ChatMessage.Role.USER)
        .exclude(user_id="")
        .exclude(user_id__startswith="anon:")
        .annotate(mark=Subquery(last_run))
        .filter(Q(mark__isnull=True) | Q(server_timestamp__gt=F("mark")))
        .order_by()
        .values_list("user_id", flat=True)
        .distinct()
    )
    edited = PersonalizationSettings.objects.filter(
        Q(last_run_at__isnull=True, instructions_updated_at__isnull=False)
        | Q(instructions_updated_at__gt=F("last_run_at"))
    ).values_list("user_id", flat=True)
    candidates = set(prompted) | set(edited)
    off = PersonalizationSettings.objects.filter(
        user_id__in=candidates, profile_enabled=False
    ).values_list("user_id", flat=True)
    return sorted(candidates - set(off))


def nightly_candidates(now: datetime, active_days: int) -> list[str]:
    """Users the nightly update may serve, in the order it serves them. Cheap: no prompt screening.

    First the users who already have a Profile run, oldest `last_run_at` first. Then never-run
    users whose last prompt or Instructions change is within `active_days`, most recently active
    first. Ties break on user id. Logged-out ids are left out (see `users_to_screen`).
    """
    candidates = set(users_to_screen())
    if not candidates:
        return []
    rows = {
        user_id: (last_run, edited)
        for user_id, last_run, edited in PersonalizationSettings.objects.filter(
            user_id__in=candidates
        ).values_list("user_id", "last_run_at", "instructions_updated_at")
    }
    ran = sorted(
        (u for u in candidates if rows.get(u, (None, None))[0] is not None),
        key=lambda u: (rows[u][0], u),
    )
    never = candidates - set(ran)
    last_prompt = dict(
        ChatMessage.objects.filter(role=ChatMessage.Role.USER, user_id__in=never)
        .values("user_id")
        .annotate(last=Max("server_timestamp"))
        .values_list("user_id", "last")
    )

    def activity(user_id):
        times = [t for t in (last_prompt.get(user_id), rows.get(user_id, (None, None))[1]) if t]
        return max(times) if times else None

    cutoff = now - timedelta(days=active_days)
    active = {u: activity(u) for u in never}
    fresh = [u for u in sorted(never) if active[u] is not None and active[u] >= cutoff]
    # sorted() is stable, so equal activity keeps the user id order from the first sort.
    fresh = sorted(fresh, key=lambda u: active[u], reverse=True)
    return ran + fresh
