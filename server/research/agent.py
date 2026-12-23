"""
The research itself: one model with the read-only research tools, notes, and submit_report.

Every passage it reads goes into the run's ledger in full, every step the person may see is
recorded as an event, and the report is checked against the ledger before it is accepted.
"""

import json
import logging
from pathlib import Path

from asgiref.sync import sync_to_async
from django.db.models import Max

from .backends.base import NotFound, SearchBackend, TooBroad, render
from .budget import Budget
from .category import Categories
from .ledger import Ledger
from .loop.base import Limits, LoopResult, ModelLoop, ShouldStop, Tool, ToolReply
from .models import ResearchEvent, ResearchRun
from .report import Report, ReportError, check, correct, parse, parse_finding

PROMPT = Path(__file__).parent / "prompts" / "research.md"
MAX_NOTES = 40
# Turns beyond the tool calls: notes, the report, its repair and the closing word.
EXTRA_TURNS = 20
LIMIT_REPLY = "The research limit is reached. Call submit_report now with what you have."

logger = logging.getLogger("chat.research")


def add_event(run_id, type: str, args: dict | None = None) -> None:
    """One step the person can see."""
    last = ResearchEvent.objects.filter(run_id=run_id).aggregate(n=Max("seq"))["n"] or 0
    ResearchEvent.objects.create(run_id=run_id, seq=last + 1, type=type, args=args or {})


def _object(required: tuple, **properties) -> dict:
    return {"type": "object", "properties": properties, "required": list(required)}


_STRING = {"type": "string"}
_REFS = {"type": "array", "items": _STRING}


def _text(description: str) -> dict:
    return {**_STRING, "description": description}


_REF = _text('A ref as the tools spell it, for example "Berakhot 2a:3".')
_ITEMS = {
    "type": "array",
    "items": {
        "oneOf": [
            _object(
                ("kind", "text", "refs"),
                kind={"enum": ["claim", "synthesis"]},
                text=_STRING,
                refs=_REFS,
            ),
            _object(
                ("kind", "text", "ref"),
                kind={"const": "quote"},
                text=_STRING,
                ref=_STRING,
                translation={
                    "type": "string",
                    "description": "Empty for a Hebrew quote in a Hebrew report.",
                },
            ),
        ]
    },
}
_ITEMS["description"] = (
    "claim: what a source says. synthesis: your own drawing together. quote: exact words."
)
_FINDING = _object(("heading", "items"), heading=_text("What the finding is about."), items=_ITEMS)
_POSITION = _object(("holder", "text", "refs"), holder=_STRING, text=_STRING, refs=_REFS)
_REPORT = _object(
    ("title", "short_answer", "findings"),
    title=_text("What the report is about, in its language."),
    short_answer=_ITEMS,
    findings={"type": "array", "items": _FINDING, "description": "The body, one heading a topic."},
    disagreements={
        "type": "array",
        "description": "Where authorities differ: a topic needs at least two positions.",
        "items": _object(
            ("topic", "positions"),
            topic=_STRING,
            positions={"type": "array", "items": _POSITION},
        ),
    },
    not_found={
        "type": "array",
        "items": _STRING,
        "description": "What the searches did not turn up, and apart from it what was not looked for.",
    },
)
_CORRECTION = _object(
    ("id",), id=_STRING, text=_STRING, ref=_STRING, refs=_REFS, translation=_STRING
)
_CORRECTIONS = _object(
    ("corrections",),
    corrections={
        "type": "array",
        "items": _CORRECTION,
        "description": "The id of each item as submit_report listed it, and its changed fields.",
    },
)


class ResearchAgent:
    def __init__(
        self, run: ResearchRun, backend: SearchBackend, loop: ModelLoop, budget: Budget
    ) -> None:
        self.run, self.backend, self.loop, self.budget = run, backend, loop, budget
        self.ledger = Ledger(run)
        self.categories = Categories(run.sefaria_base_url)
        self.limit_hit: str | None = None  # the limit that refused a research call
        self._accepted: Report | None = None
        self._cleaned: Report | None = None  # a first submission that had problems
        self._submitted: Report | None = None  # that submission as it came, to correct
        self._correctable: set[str] = set()
        self._returned = False

    @property
    def report(self) -> Report | None:
        """The checked report the model handed in, if it did."""
        return self._accepted or self._cleaned

    @property
    def in_repair(self) -> Report | None:
        """The cleaned report whose corrections have not come yet."""
        return None if self._accepted else self._cleaned

    async def research(self, should_stop: ShouldStop) -> LoopResult:
        language = "Hebrew" if self.run.language == "he" else "English"
        system = PROMPT.read_text(encoding="utf-8")
        system = system.replace("{language}", language)
        system = system.replace("{max_tool_calls}", str(self.run.limit_tool_calls))
        try:
            result = await self.loop.run(
                system,
                await sync_to_async(self._task)(),
                self.tools(),
                Limits(self.run.limit_tool_calls + EXTRA_TURNS, self.budget.remaining),
                # Nothing the model writes after an accepted report is used.
                lambda: self._accepted is not None or should_stop(),
                self.budget.on_usage,
            )
        finally:
            await self.categories.close()
        await self.budget.reconcile(result.cost_usd)
        return result

    def _task(self) -> str:
        run = self.run
        parts = [f"Question:\n{run.question}"]
        if run.clarification and run.answer:
            parts.append(f"You asked: {run.clarification}\nTheir answer: {run.answer}")
        parts.append("Approved plan:\n" + "\n".join(f"- {line}" for line in run.plan))
        if opened := self.ledger.opened():
            parts.append(
                "An earlier attempt was interrupted. Continue from it, within what is left. "
                "Passages already opened (you may cite them; read again before quoting):\n"
                + "\n".join(ref for ref, _ in opened)
            )
        if run.notes:
            parts.append("Your notes so far:\n" + json.dumps(run.notes, ensure_ascii=False))
        return "\n\n".join(parts)

    def tools(self) -> list[Tool]:
        return [
            self._research_tool(
                "find",
                "Search the words of the library, in Hebrew, Aramaic or English. Gives up to 10 "
                "places, each with its ref and a snippet. It matches words, so ask in the terms a "
                "source would use; the same question in another language finds other places.",
                _object(
                    ("query",),
                    query=_text("A few words the passage itself would hold."),
                    book=_text("Search only in this book or part of the library."),
                ),
                self._find,
            ),
            self._research_tool(
                "browse",
                "See what is in a category, a book or a place in one, or find titles and places "
                "from a few words about a topic. Gives names and refs to open, not text.",
                _object(
                    (), path=_text("A path, title or a few words. Empty lists the top categories.")
                ),
                self._browse,
            ),
            self._research_tool(
                "read",
                "The text of a ref, segment by segment, in the original and, where the library has "
                "one, in translation. A long passage is cut and says so; a whole book is refused.",
                _object(("ref",), ref=_REF),
                self._read,
            ),
            self._research_tool(
                "links",
                "The texts tied to a ref, by kind: the commentaries on it, its sources, parallels "
                "and later works that cite it. Gives up to 60 refs to read, not their text. It "
                "finds the commentary that disputes a passage when a word search does not.",
                _object(("ref",), ref=_REF),
                self._links,
            ),
            self._research_tool(
                "resolve",
                "Check that a ref exists and get its canonical English and Hebrew form. It gives "
                "no text; an answer that names only the book has not found the place in it.",
                _object(("ref",), ref=_REF),
                self._resolve,
            ),
            Tool(
                "note",
                "Save a short finding with its refs. Notes are kept if the research is cut off, "
                "and the report is then built from them.",
                _FINDING,
                self._note,
            ),
            Tool(
                "submit_report",
                "Hand in the finished report. Code checks each quote against the passage it cites "
                "and each ref against what was read, then accepts it or lists what to correct.",
                _REPORT,
                self._submit,
            ),
            Tool(
                "correct_report",
                "After submit_report listed problems: correct those items by their ids, in one "
                "call. Send only the fields that change.",
                _CORRECTIONS,
                self._correct,
            ),
        ]

    def _research_tool(self, name: str, description: str, schema: dict, action) -> Tool:
        async def call(data: dict) -> ToolReply:
            if reason := await self.budget.take_tool_call():
                self.limit_hit = self.limit_hit or reason
                return ToolReply(LIMIT_REPLY, is_error=True)
            values = {k: data.get(k) or "" for k in schema["properties"]}
            if any(not isinstance(v, str) for v in values.values()) or any(
                not values[k] for k in schema["required"]
            ):
                return ToolReply("Invalid input.", is_error=True)
            try:
                return ToolReply(await action(**values))
            except TooBroad:
                return ToolReply(
                    "That names a whole work, which is too much at once. Browse it and name "
                    "a chapter, daf or section.",
                    is_error=True,
                )
            except NotFound:
                return ToolReply(
                    "There is no such text in the library under that spelling. Check the book "
                    "and part names against a ref a tool gave you.",
                    is_error=True,
                )
            except Exception as exc:
                # The type only: messages of HTTP errors hold the query or the ref.
                logger.warning(
                    "research run=%s tool=%s error=%s", self.run.id, name, type(exc).__name__
                )
                await self._event("failed", {"type": "search" if name == "find" else name})
                return ToolReply("The library could not answer. Try another way.", is_error=True)

        return Tool(name, description, schema, call)

    async def _event(self, type_: str, args: dict | None = None) -> None:
        await sync_to_async(add_event)(self.run.id, type_, args)

    async def _find(self, query: str, book: str) -> str:
        await self._event("search", {"query": query})
        return render(await self.backend.find(query, book=book))

    async def _browse(self, path: str) -> str:
        listing = await self.backend.browse(path)
        if listing.title:  # the top of the library has no name to show
            await self._event("browse", {"title": listing.title, "he": listing.he_title})
        return render(listing)

    async def _read(self, ref: str) -> str:
        if getattr(self.backend, "gives_category", False):
            passage = await self.backend.read(ref)
        else:
            passage = await self.categories.read(self.backend.read, ref)
        await sync_to_async(self.ledger.save)(passage)
        args = {"ref": passage.ref, "he": passage.he_ref, "category": passage.category}
        await self._event("read", args)
        return render(passage)

    async def _links(self, ref: str) -> str:
        links = await self.backend.links(ref)
        opened = await sync_to_async(self.ledger.find)(ref)
        await self._event("links", {"ref": ref, "he": opened.he_ref if opened else ""})
        return render(links)

    async def _resolve(self, ref: str) -> str:
        resolved = await self.backend.resolve(ref)
        return f"{resolved.ref} ({resolved.he_ref})" if resolved else "There is no such ref."

    async def _note(self, data: dict) -> ToolReply:
        try:
            parse_finding(data)
        except ReportError as exc:
            return ToolReply(str(exc), is_error=True)
        if len(self.run.notes) >= MAX_NOTES:
            return ToolReply("No room for more notes.", is_error=True)
        self.run.notes.append(data)
        rows = ResearchRun.objects.filter(pk=self.run.pk)
        await sync_to_async(rows.update)(notes=self.run.notes)
        return ToolReply("Saved.")

    async def _submit(self, data: dict) -> ToolReply:
        if self._accepted:
            return ToolReply("Already submitted.")
        await self._event("check")
        try:
            report = parse(data)
        except ReportError as exc:
            if self._returned:
                return ToolReply(f"Not accepted: {exc}", is_error=True)
            self._returned = True
            return ToolReply(f"Not accepted: {exc}. Fix it and submit again.", is_error=True)
        checked = await sync_to_async(check)(report, self.ledger)
        if checked.correctable and not self._returned:
            self._returned, self._cleaned = True, checked.report
            self._submitted, self._correctable = report, checked.correctable
            return ToolReply(
                "The report has problems. Do not send it again: call correct_report once, with "
                "the id and the changed fields (text, ref, refs, translation) of each item "
                "below that you can correct. The rest of the report is kept. What was removed "
                "and is not corrected, or is still wrong, stays removed.\n- "
                + "\n- ".join(checked.problems),
                is_error=True,
            )
        self._accepted = checked.report
        return ToolReply("Accepted. Write nothing more.")

    async def _correct(self, data: dict) -> ToolReply:
        """The one repair. Whatever comes of it is final."""
        if self._accepted:
            return ToolReply("Already submitted.")
        if not self._submitted:
            return ToolReply(
                "There is nothing to correct. Hand in the report with submit_report.",
                is_error=True,
            )
        await self._event("check")
        corrections = data.get("corrections") if isinstance(data, dict) else None
        if not isinstance(corrections, list):
            corrections = []
        report = correct(self._submitted, corrections, self._correctable)
        self._accepted = (await sync_to_async(check)(report, self.ledger)).report
        return ToolReply("Accepted. Write nothing more.")
