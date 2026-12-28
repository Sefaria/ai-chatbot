"""
A source sheet from a report, for the person to finish: its headings, and under them its
sources, each once, in the library's own words. None of the assistant's prose or translations.

The sheet is saved unlisted, and its address is kept in the run's report, so there is one.
While it is being made the report holds {"pending": <time>} in its place; no row stays locked.
If Sefaria saved a sheet and its answer was lost, a retry makes a second unlisted one: Sefaria
offers no key against that.
"""

import asyncio
import html
import logging
from datetime import datetime, timedelta

import httpx
from asgiref.sync import async_to_sync
from django.db import transaction
from django.utils import timezone

from chat.auth import Actor
from chat.V2.agent.sefaria_client import SefariaClient
from chat.V2.agent.source_sheet_serializer import serialize_source_sheet_payload

from . import states
from .ledger import Ledger, ref_key
from .models import ResearchRun
from .report import _WORDS

logger = logging.getLogger("chat.research")

CLIENT_SECONDS = 15  # of one request
TOTAL_SECONDS = 40  # of the whole sheet; a claim older than this is dead
AT_ONCE = 8  # texts asked for together
_SUMMARY = {
    "en": "Sources on the question: {question} Collected by Sefaria's Library Assistant (AI).",
    "he": "מקורות לשאלה: {question} נאספו על ידי עוזר הספרייה של ספריא (בינה מלאכותית).",
}


class SheetFailed(Exception):
    """The sheet was not made. Nothing was kept, so it can be asked for again."""


class SheetPending(Exception):
    """Another request is making this run's sheet now."""


def _refs(items: list[dict]) -> list[str]:
    return [ref for item in items for ref in item.get("refs", [item.get("ref")]) if ref]


def _sections(report: dict) -> list[tuple[str, list[str]]]:
    """(heading, refs) in report order. The short answer draws on what follows, so only what
    is cited nowhere below stays under it."""
    words = _WORDS.get(report["lang"], _WORDS["en"])
    below = [(f["heading"], _refs(f["items"])) for f in report["findings"]]
    below += [(d["topic"], _refs(d["positions"])) for d in report["disagreements"]]
    taken = {ref_key(ref) for _, refs in below for ref in refs}
    top = [ref for ref in _refs(report["short_answer"]) if ref_key(ref) not in taken]
    taken |= {ref_key(ref) for ref in top}
    # A partial report may list what it read without citing it
    rest = [s["ref"] for s in report["sources"] if ref_key(s["ref"]) not in taken]

    seen, sections = set(), []
    for heading, refs in [(words["short_answer"], top), *below, (words["sources"], rest)]:
        new = {ref_key(ref): ref for ref in refs if ref_key(ref) not in seen}
        seen |= new.keys()
        if new:
            sections.append((heading, list(new.values())))
    return sections


def _plain(text: str) -> str:
    return " ".join(text.replace("<", "").replace(">", "").split())


async def _texts(client: SefariaClient, refs: list[str]) -> dict[str, dict]:
    """Each ref's text; a ref the library does not have is left out."""
    room = asyncio.Semaphore(AT_ONCE)

    async def one(ref: str) -> dict | None:
        async with room:
            try:
                return await client.sheet_text(ref)
            except httpx.HTTPStatusError as exc:
                # Anything else may pass: a sheet made now would lack the source for good.
                if exc.response.status_code in (400, 404):
                    return None
                raise

    found = await asyncio.gather(*map(one, refs))
    return {ref: text for ref, text in zip(refs, found, strict=True) if text}


async def _save(run: ResearchRun, actor: Actor, sections: list) -> dict:
    base_url = Ledger(run).base_url
    client = SefariaClient(base_url=base_url, timeout=CLIENT_SECONDS)
    client.set_user_session(actor.sefaria_user_id, actor.encrypted_token)
    try:
        refs = [ref for _, under in sections for ref in under]
        texts = await _texts(client, refs)
        if not texts:
            raise SheetFailed
        he = {source["ref"]: source["he"] for source in run.report["sources"]}
        sources = []
        for heading, under in sections:
            if found := [ref for ref in under if ref in texts]:
                sources.append({"outsideText": html.escape(heading)})
                sources += [
                    {"ref": ref, "heRef": he.get(ref) or ref, "text": texts[ref]} for ref in found
                ]
        title = _plain(run.report["title"])
        payload = serialize_source_sheet_payload(title=title, summary="", sources=sources)
        summary = _SUMMARY.get(run.report["lang"], _SUMMARY["en"])
        payload["summary"] = summary.format(question=_plain(run.question))
        sheet_id = await client.post_source_sheet(payload)
    finally:
        await client.close()
    url = f"{base_url}/sheets/{sheet_id}"
    return {"id": sheet_id, "url": url, "skipped": len(refs) - len(texts)}


def _locked(run_id) -> ResearchRun | None:
    return ResearchRun.objects.select_for_update().filter(pk=run_id).first()


def _keep(run: ResearchRun, sheet: dict | None) -> None:
    """Put `sheet` in the run's report, or take the entry out. Call with the row locked."""
    report = {key: value for key, value in run.report.items() if key != "sheet"}
    run.report = {**report, "sheet": sheet} if sheet else report
    run.save(update_fields=["report", "updated_at"])


def _fresh(claim: dict) -> bool:
    age = timezone.now() - datetime.fromisoformat(claim["pending"])
    return age < timedelta(seconds=TOTAL_SECONDS)


async def _save_in_time(run: ResearchRun, actor: Actor, sections: list) -> dict:
    async with asyncio.timeout(TOTAL_SECONDS):
        return await _save(run, actor, sections)


def make_sheet(run_id, actor: Actor) -> dict:
    """The run's sheet, made on the first call: {"id", "url", "skipped"}.

    The run is claimed, Sefaria is asked with no transaction open, and the sheet is then
    stored. A second click meanwhile raises SheetPending.
    """
    with transaction.atomic():
        run = _locked(run_id)
        if not run or not run.report:
            raise states.WrongState
        if sheet := run.report.get("sheet"):
            if "url" in sheet:
                return sheet
            if _fresh(sheet):
                raise SheetPending
        sections = _sections(run.report)
        if not sections:
            raise states.WrongState
        claim = {"pending": timezone.now().isoformat()}
        _keep(run, claim)

    try:
        made = async_to_sync(_save_in_time)(run, actor, sections)
    except BaseException as exc:
        with transaction.atomic():
            current = _locked(run_id)
            if current and current.report and current.report.get("sheet") == claim:
                _keep(current, None)
        if not isinstance(exc, Exception) or isinstance(exc, SheetFailed):
            raise
        # The type only: messages of HTTP errors hold the ref.
        logger.warning("research run=%s sheet error=%s", run.id, type(exc).__name__)
        raise SheetFailed from exc

    with transaction.atomic():
        current = _locked(run_id)
        # Deleted with its chat meanwhile: nothing is put back, and the person still gets
        # the address of the sheet that was saved.
        if not current or not current.report:
            return made
        # Ours took too long and another's finished first
        if "url" in (other := current.report.get("sheet") or {}):
            return other
        _keep(current, made)
    return made
