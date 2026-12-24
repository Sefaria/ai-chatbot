"""Chat-to-edit: one synchronous model call that changes the Profile, or refuses.

The Settings box sends a request of at most 300 characters. Code refuses the clear cases first
(never-store topics) without a model call; the model handles the rest
and may refuse too. A change goes through the same code checks as a job write and is stored only
if the Profile revision is still the one it was computed from. The quota is taken by the API
handler. Returns ("applied" | "refused", reason); on a refusal nothing changed.
"""

from __future__ import annotations

import logging
from datetime import datetime

from django.utils import timezone

from chat.models import ProfileSection
from chat.V2.prompts.chapters import chapter_source, load_chapter

from . import config, tracing
from .checks import check_profile, never_store_text, normalize_heading
from .core_slots import CORE_HEADINGS, CORE_KEYS
from .llm import AnthropicLLMClient, BoundedLLMClient, LLMClient, MeteredLLMClient, Usage
from .parsing import clean_text, parse_json_object
from .profile_store import (
    SectionData,
    get_sections,
    get_settings,
    record_run_guarded,
    render_profile,
    replace_sections,
)
from .signals import is_sensitive

USER_ORIGIN = ProfileSection.Origin.USER.value

logger = logging.getLogger(__name__)

CHAPTER = "profile_alter"
MAX_REASON = 200

REASONS = {
    "never_store": "LA does not keep anything about health, family, location, observance or the like.",
    "profile_off": "Your Profile is off. Turn it on in Settings to change it.",
    "empty": "Tell LA what to change, in a few words.",
    "bad_reply": "LA could not make that change. Please try again.",
    "changed": "Your Profile changed while LA was working. Please try again.",
    "busy": "Your Profile was being updated. Try again in a moment.",
    "check": "That change would not pass LA's checks for the Profile.",
}


def _refuse(code: str) -> tuple[str, str]:
    return "refused", REASONS[code]


def _profile_block(sections: list[SectionData]) -> str:
    return (
        "\n\n".join(f"[{s.key or 'dynamic'}] {s.heading}\n{clean_text(s.body)}" for s in sections)
        or "(empty)"
    )


def _entries(parsed: dict) -> list[dict] | None:
    raw = parsed.get("sections")
    if not isinstance(raw, list) or not raw:
        return None
    out = []
    for entry in raw:
        # Every entry carries a heading and a body (strings); `key` may be absent or null.
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("body"), str)
            or not isinstance(entry.get("heading"), str)
        ):
            return None
        key = entry.get("key")
        if key is not None and key not in CORE_KEYS:
            return None
        heading = CORE_HEADINGS[key] if key else clean_text(entry["heading"])[:100]
        if not heading or (key is None and is_sensitive(heading)):
            return None
        out.append({"key": key, "heading": heading, "body": clean_text(entry["body"])})
    return out


_CORE_KEY_BY_HEADING = {normalize_heading(h): k for k, h in CORE_HEADINGS.items()}


def _apply(sections: list[SectionData], entries: list[dict], now: datetime) -> list[SectionData]:
    """The sections with the edits in; each edited section is `user`. An empty body removes.

    An entry with a `key` matches that core slot, whatever its stored heading says. An entry
    without one matches by heading any row, core or dynamic; a heading that names a core slot is
    that slot, so a core heading never becomes a dynamic section."""
    rows = [SectionData(**vars(s)) for s in sections]
    for e in entries:
        key = e.get("key")
        if not key:
            norm = normalize_heading(e["heading"])
            key = _CORE_KEY_BY_HEADING.get(norm)
            if key:
                # A core heading is the core slot: drop dynamic rows that repeat it.
                rows = [
                    r
                    for r in rows
                    if not (r.kind != "core" and normalize_heading(r.heading) == norm)
                ]
            else:
                match = next((r for r in rows if normalize_heading(r.heading) == norm), None)
                key = match.key if match else None
        if key:
            match = next((r for r in rows if r.key == key), None)
        if not e["body"]:
            if match:
                rows.remove(match)
            continue
        if match:
            match.body, match.origin, match.last_supported_at = e["body"], USER_ORIGIN, now
        else:
            rows.append(
                SectionData(
                    key,
                    "core" if key else "dynamic",
                    CORE_HEADINGS[key] if key else e["heading"],
                    e["body"],
                    USER_ORIGIN,
                    now,
                    0,
                )
            )
    order = {k: i for i, k in enumerate(CORE_KEYS)}
    core = sorted((r for r in rows if r.kind == "core"), key=lambda r: order.get(r.key, 99))
    ordered = core + [r for r in rows if r.kind != "core"]
    for i, r in enumerate(ordered):
        r.position = i
    return ordered


def _check(before: list[SectionData], final: list[SectionData], llm: LLMClient):
    """The code checks on the whole Profile, then the model's never-store check on each section the
    edit changed. As in the job, a stored section is not asked about again: read together, sections
    that each passed alone can get a "yes", which refused every later edit."""
    result = check_profile(final, None) if final else None
    if result and not result.ok:
        return result
    known = {(s.key, s.heading, s.body) for s in before}
    for s in final:
        if (s.key, s.heading, s.body) not in known:
            result = check_profile([s], llm)
            if not result.ok:
                return result
    return result


def _edit(user_id: str, request: str, llm: LLMClient | None, rec: dict) -> tuple[str, str]:
    if not get_settings(user_id).profile_enabled:
        return _refuse("profile_off")
    cfg = config.get()
    text = clean_text(request or "")[: cfg.max_edit_request]
    if not text:
        return _refuse("empty")
    if never_store_text(text):
        return _refuse("never_store")
    rec["request"] = text  # kept for the edit trace only once the never-store check passed

    # No retries inside the SDK (they would multiply the timeout); the deadline covers the whole edit.
    base = llm or AnthropicLLMClient()
    if hasattr(base, "with_max_retries"):
        base = base.with_max_retries(0)
    # The never-store check's calls count in the run's cost as well as the edit call.
    usage = rec.setdefault("usage", Usage())
    llm = MeteredLLMClient(BoundedLLMClient(base, cfg.model_timeout), usage)
    for _ in range(2):
        current = get_settings(user_id)
        status, reason = _attempt(user_id, text, llm, rec, current, cfg)
        if status != "moved":
            return status, reason
        # The Profile moved under the edit. A Clear discards the edit; anything else gets one retry
        # from the fresh Profile.
        if get_settings(user_id).cleared_at != current.cleared_at:
            return _refuse("changed")
    return _refuse("busy")


def _attempt(user_id, text, llm, rec, current, cfg) -> tuple[str, str]:
    """One read, model call, check and write. ("moved", "") when the write lost the revision race."""
    rec["base_revision"] = current.profile_revision
    sections = get_sections(user_id)
    rec["profile_before"] = render_profile(sections)
    user = f"<profile>\n{_profile_block(sections)}\n</profile>\n<request>{text}</request>"
    try:
        result = llm.complete(
            system=load_chapter(CHAPTER),
            user=user,
            model=cfg.model,
            max_tokens=cfg.edit_max_tokens,
            timeout=cfg.model_timeout,
        )
        raw = result.text
        rec["model_reply"] = raw
    except Exception as exc:  # a model error: nothing changes
        logger.warning("profile edit failed: %s", type(exc).__name__)
        return _refuse("bad_reply")
    parsed = parse_json_object(raw)
    if not parsed or parsed.get("status") not in ("applied", "refused"):
        return _refuse("bad_reply")
    if parsed["status"] == "refused":
        reason = clean_text(str(parsed.get("reason") or ""))[:MAX_REASON]
        return "refused", reason or REASONS["bad_reply"]
    entries = _entries(parsed)
    if entries is None:
        return _refuse("bad_reply")

    final = _apply(sections, entries, timezone.now())
    try:
        result = _check(sections, final, llm)
    except Exception as exc:  # the check's model call failed or ran out of time
        logger.warning("profile edit check failed: %s", type(exc).__name__)
        return _refuse("bad_reply")
    if result and not result.ok:
        logger.info("profile edit rejected by check: %s", result.failed)
        rec["check_code"] = result.failed
        if result.failed in ("never_store_terms", "never_store_model"):
            return _refuse("never_store")
        return _refuse("check")
    if not replace_sections(
        user_id,
        current.profile_revision,
        final,
        updated_by="you_la",
        processed_through=None,
        set_notice=False,
    ):
        return "moved", ""
    reason = clean_text(str(parsed.get("reason") or ""))[:MAX_REASON]
    rec["profile_after"] = render_profile(final)
    return "applied", reason or "Done."


def edit_profile(user_id: str, request: str, *, llm: LLMClient | None = None) -> tuple[str, str]:
    """Run one edit and record it as one `ProfileWriterRun` (trigger `edit`, window `edit`)."""
    started = timezone.now()
    rec: dict = {}
    try:
        status, reason = _edit(user_id, request, llm, rec)
    except Exception as exc:
        _record(user_id, started, rec, "failed", f"error:{type(exc).__name__}")
        tracing.log_edit(user_id, rec, "failed", f"error:{type(exc).__name__}", "")
        raise
    if status == "applied":
        run_status = "applied"
    elif reason in (REASONS["bad_reply"], REASONS["changed"], REASONS["busy"]):
        run_status = "failed"
    else:
        run_status = "rejected"
    code = _reason_code(status, reason, rec)
    _record(user_id, started, rec, run_status, code)
    tracing.log_edit(user_id, rec, run_status, code, reason)
    return status, reason


_CODE_BY_REASON = {text: code for code, text in REASONS.items()}


def _reason_code(status: str, reason: str, rec: dict) -> str:
    """A short fixed code for the run row; model prose is never stored."""
    if status == "applied":
        return "applied"
    if rec.get("check_code") == "never_store_unparseable":
        return "never_store_unparseable"
    return _CODE_BY_REASON.get(reason, "model_refused")


def _record(user_id: str, started: datetime, rec: dict, status: str, reason: str) -> None:
    """Store the run row: fixed codes, cost and the stored Profile only (`profile_after` just for an
    applied edit). A failure to store never changes the edit's result."""
    usage = rec.get("usage") or Usage()
    try:
        record_run_guarded(
            expected_revision=(
                rec["base_revision"] + (1 if status == "applied" else 0)
                if "base_revision" in rec
                else None
            ),
            user_id=user_id,
            trigger="edit",
            window="edit",
            started_at=started,
            finished_at=timezone.now(),
            extraction="",  # the request is user text: a run row never holds it
            profile_before=rec.get("profile_before", ""),
            profile_after=rec.get("profile_after", ""),
            chapter_hashes={CHAPTER: chapter_source(CHAPTER)},
            model=usage.model,
            input_tokens=usage.input_tokens or None,
            output_tokens=usage.output_tokens or None,
            cost_usd=round(usage.cost_usd, 6) if usage.input_tokens else None,
            status=status,
            reason=(reason or "")[:MAX_REASON],
        )
    except Exception:
        logger.warning("Could not record the profile edit run", exc_info=True)
