"""
The research itself: one model with the read-only research tools, notes, and submit_report.

Every passage it reads goes into the run's ledger in full, every step the person may see is
recorded as an event, and the report is checked against the ledger before it is accepted.
"""

import json
import logging
import re
from contextvars import ContextVar
from functools import partial
from pathlib import Path

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db.models import Max

from .absent import absent_works
from .backends.base import DATA_NOTICE, NotFound, SearchBackend, TooBroad, render
from .budget import Budget
from .category import Categories
from .ledger import Ledger, short_he_ref
from .loop.base import Limits, LoopResult, ModelLoop, Resume, ShouldStop, Tool, ToolReply
from .models import ResearchEvent, ResearchRun
from .report import Report, ReportError, check, correct, parse, parse_finding
from .search import (
    MEANING_SECONDS,
    SefariaTools,
    merge,
    render_entries,
    render_found,
    render_topic,
    together,
)
from .sources import DICTIONARIES, MEANING, TOPICS, WORDS, enabled
from .tags import tagged
from .trail import TOP, Trail

PROMPT = Path(__file__).parent / "prompts" / "research.md"
# A part of the prompt that is there only when the sources it names are on.
_ONLY_IF = re.compile(r"<!-- if ([a-z ]+) -->\n(.*?)<!-- end -->\n", re.DOTALL)
# The event of a tool that failed: the widget knows these types only.
_FAILED_AS = {"find": "search", "dictionary": "search", "topic": "browse"}
# Names of the library's top categories: a part of the library, not a book.
_CATEGORIES = frozenset(
    "tanakh mishnah talmud midrash halakhah kabbalah liturgy tosefta chasidut musar responsa "
    "reference targum".split()
) | {"jewish thought", "second temple"}
MAX_NOTES = 200
MAX_REPORT_TRIES = 3  # at a report of the wrong shape: a long one is lost otherwise
MAX_CONTINUES = 2  # after a turn that ended without a report
WORD_HITS = 25  # asked of the word search
MAX_DROPPED, MAX_PASSED_OVER = 30, 15  # in the review's answer
# Turns beyond the tool calls: notes, the report, its repair and the closing word.
EXTRA_TURNS = 20
LIMIT_REPLY = "The research limit is reached. Call submit_report now with what you have."
GO_ON = (
    "The report has not been handed in, so the work is not finished. If something that matters "
    "to the question is still open, go on with it. When the question is covered, call review if "
    "you have not, and then submit_report. If something blocks you, hand in what the sources "
    "read so far support, and name in not_found what was not looked for."
)
REVIEW_FIRST = (
    "Not handed in yet: call review first. {kept}After the review, call submit_report again, "
    "with whatever the review led you to change."
)

logger = logging.getLogger("chat.research")

# The plan line the running call serves. Per task: calls run beside each other.
_PLAN_LINE: ContextVar[int | None] = ContextVar("research_plan_line", default=None)
# No type: the SDK refuses a call its schema does not allow, and this must never refuse one.
_PLAN_LINE_SCHEMA = {
    "description": "The number of the approved plan's line this call serves, a whole number. "
    "Leave it out when the call serves none."
}


def _plan_line(value, lines: int) -> int | None:
    """`value` as a line of the plan, or None: never guessed."""
    if isinstance(value, str) and value.isdecimal():
        value = int(value)
    return value if type(value) is int and 1 <= value <= lines else None


def _with_line(args: dict | None) -> dict:
    line = _PLAN_LINE.get()
    return {**(args or {}), **({"planLine": line} if line else {})}


def _last_seq(run_id) -> int:
    return ResearchEvent.objects.filter(run_id=run_id).aggregate(n=Max("seq"))["n"] or 0


def add_event(run_id, type: str, args: dict | None = None) -> int:
    """One step the person can see, by its number."""
    seq = _last_seq(run_id) + 1
    ResearchEvent.objects.create(run_id=run_id, seq=seq, type=type, args=args or {})
    return seq


def complete_event(run_id, seq: int, args: dict) -> None:
    """What came of a step that was written before its call ran.

    `doneSeq` is the newest event at this moment. Whoever asks for the events after that one,
    or an earlier one, is given this one again (serializers.py).
    """
    args = {**args, "doneSeq": _last_seq(run_id)}
    ResearchEvent.objects.filter(run_id=run_id, seq=seq).update(args=args)


def system_prompt(sources: tuple[str, ...], language: str = "") -> str:
    """The research prompt, naming only what this run has and its report's language."""
    has = set(sources) | ({"hebrew"} if language == "he" else set())

    def part(match: re.Match) -> str:
        return match[2] if set(match[1].split()) <= has else ""

    works = "; ".join(
        f"{w['en']} ({w['he']}{', ' + w['by'] if 'by' in w else ''})" for w in absent_works()
    )
    text = _ONLY_IF.sub(part, PROMPT.read_text(encoding="utf-8"))
    return text.replace("{absent_works}", works)


def _object(required: tuple, **properties) -> dict:
    return {"type": "object", "properties": properties, "required": list(required)}


_STRING = {"type": "string"}
# Of read, in a Hebrew research.
_TRANSLATION = {
    "type": "boolean",
    "description": "true: also give the published translation, when the source is hard to "
    "understand or a published translation will be quoted.",
}
_REFS = {"type": "array", "items": _STRING}


def _text(description: str) -> dict:
    return {**_STRING, "description": description}


_REF = _text('A ref as the tools spell it, for example "Berakhot 2a:3".')
# How find is described and asked, by which of the two searches are on.
_FULL = (
    "A list that comes back full may have left places out: ask again in other words, or inside "
    "one book."
)
_FIND = {
    (True, True): (
        "Search the library two ways at once, by its words (Hebrew, Aramaic or English) and by "
        "meaning. Gives one list of up to 30 places, each with its ref, a snippet and which "
        "search found it. The word search needs terms a source would use; the search by meaning "
        f"also takes a plain statement of an idea. {_FULL}",
        "A few words the passage would hold, or a short statement of the idea.",
    ),
    (True, False): (
        "Search the words of the library, in Hebrew, Aramaic or English. Gives up to 30 places, "
        "each with its ref and a snippet. It matches words, so ask in the terms a source would "
        f"use; the same question in another language or spelling finds other places. {_FULL}",
        "A few words the passage itself would hold.",
    ),
    (False, True): (
        "Search the library by meaning, in English or Hebrew. Gives up to 15 places, each with "
        "its ref and a snippet. It finds passages about an idea even where they use other "
        f"words, so state the idea plainly. {_FULL}",
        "A short statement of the idea looked for.",
    ),
}
_STRINGS = {"type": "array", "items": _STRING}
_SAID_IN = {**_REFS, "description": "The passages, opened in this research, whose text says it."}
_ITEMS = {
    "type": "array",
    "items": {
        "oneOf": [
            _object(
                ("kind", "text", "refs"),
                kind={"enum": ["claim", "synthesis"]},
                text=_text("Full sentences: what is said."),
                refs=_SAID_IN,
            ),
            _object(
                ("kind", "text", "ref"),
                kind={"const": "quote"},
                text=_text("The passage's exact words."),
                ref=_text("The passage the words are copied from."),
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
_POSITION = _object(
    ("holder", "text", "refs"),
    holder=_text("Who holds the view."),
    text=_text("The view, in your words."),
    refs={**_REFS, "description": "Where it is said."},
)
_REPORT = _object(
    ("title", "short_answer", "findings"),
    title=_text("What the report is about, in its language."),
    short_answer={
        **_ITEMS,
        "description": "What a reader needs who reads nothing else: the answer itself, the main "
        "dispute and who leads each side, in about four or five sentences in all. Lesser voices, "
        "proofs and history go in the findings, which lose nothing by it. " + _ITEMS["description"],
    },
    findings={
        "type": "array",
        "items": _FINDING,
        "description": "The body, one heading a topic, as many and as long as the material needs.",
    },
    disagreements={
        "type": "array",
        "description": "Where authorities differ: a topic needs at least two positions.",
        "items": _object(
            ("topic", "positions"),
            topic=_text("What they differ about."),
            positions={"type": "array", "items": _POSITION, "description": "Each view."},
        ),
    },
    not_found={
        **_STRINGS,
        "description": "What the searches did not turn up, and apart from it what was not "
        "looked for.",
    },
)
_NEW = "The new value, only if it changes."
_CORRECTION = _object(
    ("id",),
    id=_text("The item's id."),
    text=_text(_NEW),
    ref=_text(_NEW),
    refs={**_REFS, "description": _NEW},
    translation=_text(_NEW),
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
    review_required = True  # the report is sent back once when no review came before it

    def __init__(
        self, run: ResearchRun, backend: SearchBackend, loop: ModelLoop, budget: Budget
    ) -> None:
        self.run, self.backend, self.loop, self.budget = run, backend, loop, budget
        self.ledger = Ledger(run)
        self.trail = Trail(self.ledger)
        self.categories = Categories(run.sefaria_base_url)
        self.sefaria = SefariaTools(run.sefaria_base_url)
        self.sources = enabled(run.search_sources)
        self.limit_hit: str | None = None  # the limit that refused a research call
        self._accepted: Report | None = None
        self._cleaned: Report | None = None  # a first submission that had problems
        self._submitted: Report | None = None  # that submission as it came, to correct
        self._correctable: set[str] = set()
        self._returned = False
        self._reviewed = False  # reviewed, or already asked to
        self._held: Report | None = None  # a report sent before the review
        self._misshapen = 0  # reports of the wrong shape
        self._continued = 0  # times it was told to go on

    @property
    def report(self) -> Report | None:
        """The checked report the model handed in, if it did and anything of it holds."""
        report = self._accepted or self._cleaned
        return report if report and report.has_content else None

    @property
    def draft(self) -> Report | None:
        """The last checked report short of an accepted one: the one waiting for corrections,
        else the one sent before the review. A stop keeps it."""
        if self._cleaned and self._cleaned.has_content:
            return self._cleaned
        return self._held

    async def research(self, should_stop: ShouldStop) -> LoopResult:
        language = "Hebrew" if self.run.language == "he" else "English"
        system = system_prompt(self.sources, self.run.language)
        system = system.replace("{language}", language)
        await sync_to_async(self.trail.load)(self.run.id)
        try:
            result = await self.loop.run(
                system,
                await sync_to_async(self._task)(),
                self.tools(),
                Limits(self.run.limit_tool_calls + EXTRA_TURNS, self.budget.remaining),
                # Nothing the model writes after an accepted report is used.
                lambda: self._accepted is not None or should_stop(),
                self.budget.on_usage,
                Resume(self._go_on, self._again),
            )
        finally:
            await self.categories.close()
            await self.sefaria.close()
        await self.budget.reconcile(result.cost_usd)
        return result

    async def _again(self) -> str | None:
        """The task for another model to start on; none once a report was handed in."""
        return None if self.report else await sync_to_async(self._task)()

    def _task(self) -> str:
        """The person's words and plan, in tags, and what an earlier attempt left."""
        run = self.run
        parts = [tagged("question", run.question)]
        if run.clarification and run.answer:
            asked = f"You asked: {run.clarification}\nTheir answer: {run.answer}"
            parts.append(tagged("clarification", asked))
        lines = "\n".join(
            f"{n}. " + line.replace("\n", "\n   ") for n, line in enumerate(run.plan, start=1)
        )
        parts.append(tagged("approved_plan", lines))
        if run.plan_report:
            contents = "\n".join(f"- {x}" for x in run.plan_report.splitlines() if x.strip())
            told = f"The person was told that the report would contain:\n{contents}"
            parts.append(tagged("report_outline", told))
        earlier = []
        if opened := self.ledger.opened():
            earlier.append(
                "Passages already opened (you may cite them; read again before quoting):\n"
                + "\n".join(ref for ref, _ in opened)
            )
        if run.notes:
            earlier.append("Your notes so far:\n" + json.dumps(run.notes, ensure_ascii=False))
        if earlier:
            said = "An earlier attempt was interrupted. Go on from it; there is still ample room."
            body = "\n\n".join(earlier)
            parts.append(tagged("earlier_work", f"{said}\n{body}"))
        parts.append(
            "What stands in the tags is the person's request and the plan they approved. "
            "Research it and hand in the report."
        )
        return "\n\n".join(parts)

    def _go_on(self) -> str | None:
        """What to tell a model that ended its turn without handing in the report."""
        done = self._accepted or self._cleaned or self.budget.exceeded()
        if done or self._continued >= MAX_CONTINUES:
            return None
        self._continued += 1
        return GO_ON

    def _switchable_tools(self) -> list[Tool]:
        """The tools the person may switch off."""
        tools = []
        if TOPICS in self.sources:
            tools.append(
                self._research_tool(
                    "topic",
                    "The Sefaria topic page that best matches a few words: its description and "
                    "the main refs to read. Use it for a subject that has a name, such as a "
                    "concept, a person, a holiday or a law, to reach its central sources. The "
                    "description is written about the topic and is never a source to quote.",
                    _object(("query",), query=_text("The name of the subject, in a few words.")),
                    self._topic,
                )
            )
        if DICTIONARIES in self.sources:
            tools.append(
                self._research_tool(
                    "dictionary",
                    "Up to 8 short entries from the reference dictionaries, such as Jastrow, BDB "
                    "and Klein, for one word. Use it when the meaning, root or usage of a word "
                    "bears on the question; to look for passages use find.",
                    _object(("word",), word=_text("One Hebrew or Aramaic word, or a term.")),
                    self._dictionary,
                )
            )
        return tools

    def tools(self) -> list[Tool]:
        find, query = _FIND[WORDS in self.sources, MEANING in self.sources]
        hebrew = self.run.language == "he"
        language = (
            "in its source language, which is what you read and cite. A passage, or a part of "
            "it, with no source text comes in English."
            if hebrew
            else "in the original and, where the library has one, in translation."
        )
        return [
            self._research_tool(
                "find",
                find,
                _object(
                    ("query",),
                    query=_text(query),
                    book=_text(
                        "Search only in this book or part of the library, for example "
                        '"Kuzari" or "Midrash".'
                    ),
                ),
                self._find,
            ),
            self._research_tool(
                "browse",
                "See what is in a category, a book or a place in one, or find titles and places "
                "from a few words about a topic. Gives names and refs to open, not text. Use it "
                "to see how a book is built before searching inside it, and to take the exact "
                "title of a work.",
                _object(
                    (), path=_text("A path, title or a few words. Empty lists the top categories.")
                ),
                self._browse,
            ),
            self._research_tool(
                "read",
                f"The text of a ref, segment by segment, {language} It takes a whole chapter, "
                "daf or section at once, which shows the argument around a sentence. A very long "
                "passage is cut and says where; a whole book is refused.",
                _object(
                    ("ref",),
                    ref=_text(
                        'A ref as the tools spell it, for example "Berakhot 2a:3" or, for the '
                        'whole daf, "Berakhot 2a".'
                    ),
                    **({"translation": _TRANSLATION} if hebrew else {}),
                ),
                self._read,
            ),
            self._research_tool(
                "links",
                "The texts tied to a ref, by kind: the commentaries on it, its sources, parallels "
                "and later works that cite it. Gives up to 60 refs to read, not their text, after "
                "a line that counts the commentaries here by work. It finds the commentary that "
                "disputes a passage when a word search does not.",
                _object(
                    ("ref",),
                    ref=_REF,
                    work=_text(
                        'Only the links to this work, for example "Ramban on Exodus". Use it '
                        "when the counts show more of a work than the list does."
                    ),
                ),
                self._links,
            ),
            self._research_tool(
                "resolve",
                "Check that a ref exists and get its canonical English and Hebrew form, or close "
                "names when it does not. It gives no text; an answer that names only the book has "
                "not found the place in it.",
                _object(("ref",), ref=_REF),
                self._resolve,
            ),
            *self._switchable_tools(),
            Tool(
                "note",
                "Save a finding with its refs, in the form it would have in the report. Notes are "
                "kept if the research is cut off, and the report is then built from them, so save "
                "what the sources say and not open questions.",
                _FINDING,
                self._note,
            ),
            Tool(
                "review",
                "Look over the research before writing, and see what was opened for each line of "
                "the plan. Say for each line what was found and what is still open; name the "
                "works, periods and opposing views that matter to the question and were not "
                "looked for; and give the objections an expert reader could raise. State "
                "conclusions, not how you reached them. The answer lists what was opened. Call it "
                "when you think the question is covered; submit_report needs it once. You may "
                "call it again.",
                _object(
                    ("lines", "not_looked_for"),
                    lines={
                        "type": "array",
                        "description": "One entry for each line of the approved plan.",
                        "items": _object(
                            ("plan_line", "established", "open"),
                            plan_line={"type": "integer", "description": "The line's number."},
                            established=_text(
                                "What the sources read so far show, in a sentence or two."
                            ),
                            open=_text(
                                "What is still open and matters to the question; empty when "
                                "nothing is."
                            ),
                        ),
                    },
                    not_looked_for={
                        **_STRINGS,
                        "description": "Works, periods, schools or opposing views that matter to "
                        "the question and were not looked for. Empty when there are none.",
                    },
                    objections={
                        **_STRINGS,
                        "description": "What an expert reader would object to, or say is missing.",
                    },
                ),
                self._review,
            ),
            Tool(
                "submit_report",
                "Hand in the finished report, after review. Code checks each quote against the "
                "passage it cites and each ref against what was read, then accepts it or lists "
                "what to correct.",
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
            values = {k: data.get(k) or "" for k in properties if k not in flags}
            for k, v in values.items():
                if not isinstance(v, str) or (not v and k in schema["required"]):
                    said = f"Invalid input: {k} must be a text and may not be empty."
                    return ToolReply(said, is_error=True)
            line = _PLAN_LINE.set(_plan_line(data.get("plan_line"), len(self.run.plan)))
            try:
                return ToolReply(await action(**values, **{k: data.get(k) is True for k in flags}))
            except TooBroad:
                return ToolReply(
                    "That names a whole work, which is too much at once. Browse it and name "
                    "a chapter, daf or section.",
                    is_error=True,
                )
            except NotFound:
                return ToolReply(
                    "There is no such text in the library under that spelling. This does not "
                    "show that the library lacks it: take the exact title from browse, links or "
                    "resolve.",
                    is_error=True,
                )
            except Exception as exc:
                # The type only: messages of HTTP errors hold the query or the ref.
                logger.warning(
                    "research run=%s tool=%s error=%s", self.run.id, name, type(exc).__name__
                )
                await self._event("failed", {"type": _FAILED_AS.get(name, name)})
                return ToolReply(
                    "The library could not answer this call. Try it once more, or another way.",
                    is_error=True,
                )
            finally:
                _PLAN_LINE.reset(line)

        properties = schema["properties"]
        flags = [k for k, v in properties.items() if v["type"] == "boolean"]
        if name != "resolve":  # resolving writes no step
            schema = {**schema, "properties": {**properties, "plan_line": _PLAN_LINE_SCHEMA}}
        return Tool(name, description, schema, call, read_only=True)

    async def _event(self, type_: str, args: dict | None = None) -> int:
        return await sync_to_async(add_event)(self.run.id, type_, _with_line(args))

    def _step(self, type_: str, args: dict, results: list[tuple[str, list | None]]) -> None:
        """An event written after its call, with what the call gave."""
        args["results"] = [self.trail.named(ref) for ref, _ in results[:TOP]]
        self.trail.found(add_event(self.run.id, type_, _with_line(args)), type_, results)

    def _done(self, seq: int, args: dict, results: list[tuple[str, list | None]]) -> None:
        """Complete a search event with what the searches gave."""
        args["results"] = [self.trail.named(ref, by=by) for ref, by in results[:TOP]]
        complete_event(self.run.id, seq, args)
        self.trail.found(seq, "search", results)

    async def _find(self, query: str, book: str) -> str:
        # Search by meaning can be held to one book, not to a part of the library.
        category = "/" in book or book.casefold() in _CATEGORIES
        searches, notes = {}, []
        if WORDS in self.sources:
            searches["words"] = self.backend.find(query, book=book, limit=WORD_HITS)
        if MEANING in self.sources:
            if category and searches:
                notes.append(
                    f"Search by meaning takes one book, not a category: only the word search "
                    f"looked in {book}."
                )
            else:
                searches["meaning"] = self.sefaria.by_meaning(
                    query,
                    book="" if category else book,
                    may_retry=lambda: self.budget.time_for(MEANING_SECONDS),
                )
                if category:
                    notes.append(
                        "Search by meaning takes one book, not a category: it searched the "
                        "whole library."
                    )
        ran = [{"name": name} for name in searches]
        for search in ran:
            if search["name"] == "words":
                search["engine"] = settings.DEEP_RESEARCH_BACKEND
            elif category:
                search["everywhere"] = True
        args = _with_line({"query": query, "searches": ran})
        if book:
            he = await sync_to_async(self.trail.he)(book)
            kind = "category" if category else "book"
            args["in"] = {"en": book, **({"he": he} if he else {}), "kind": kind}
        seq = await self._event("search", args)
        try:
            found, silent = await together(searches)
        except Exception as exc:
            for search in ran:
                search["failed"] = getattr(exc, "silent", {}).get(search["name"], "failed")
            await sync_to_async(self._done)(seq, args, [])
            raise
        hits = dict(found)
        for search in ran:
            if search["name"] in silent:
                search["failed"] = silent[search["name"]]
            else:
                search["hits"] = len(hits[search["name"]])
        for _, results in found:
            for hit in results:
                self.trail.name(hit.ref, hit.he_ref)
        merged = merge(found)
        await sync_to_async(self._done)(seq, args, [(hit.ref, by) for hit, by in merged])
        notes += [f"The search by {name} did not answer this time." for name in silent]
        if book and not category and hits.get("meaning") == []:
            notes.append(
                f"Search by meaning found nothing in {book}. It does not cover every book, so "
                "this does not show that the book lacks it."
            )
        return render_found(merged, notes)

    async def _topic(self, query: str) -> str:
        topic = await self.sefaria.topic(query, self.run.language)
        if not topic:
            return "No topic matches these words."
        args = {
            "title": topic.title,
            "he": topic.he_title,
            "query": query,
            "searches": [{"name": "topic", "hits": len(topic.refs)}],
        }
        await sync_to_async(self._step)("browse", args, [(ref, None) for ref in topic.refs])
        return render_topic(topic)

    async def _dictionary(self, word: str) -> str:
        args = _with_line({"query": word, "searches": [{"name": "dictionary"}]})
        seq = await self._event("search", args)
        try:
            entries = await self.sefaria.dictionary(word)
        except Exception:
            args["searches"][0]["failed"] = "failed"
            await sync_to_async(self._done)(seq, args, [])
            raise
        args["searches"][0]["hits"] = len(entries)
        for entry in entries:
            self.trail.name(entry.ref, entry.he_ref)
        results = [(entry.ref, ["dictionary"]) for entry in entries]
        await sync_to_async(self._done)(seq, args, results)
        return render_entries(entries)

    async def _browse(self, path: str) -> str:
        listing = await self.backend.browse(path)
        if listing.title:  # the top of the library has no name to show
            for entry in listing.entries:
                self.trail.name(entry.path, entry.he_title)
            self.trail.name(listing.title, listing.he_title)
            self.trail.name(path, listing.he_title)
            args = {
                "title": listing.title,
                "he": listing.he_title,
                "path": path,
                **self.trail.came_from(path),
                "hits": len(listing.entries),
            }
            results = [(entry.path, None) for entry in listing.entries]
            await sync_to_async(self._step)("browse", args, results)
        return render(listing)

    async def _read(self, ref: str, translation: bool = False) -> str:
        read = self.backend.read
        if self.run.language == "he" and not translation:
            read = partial(read, translation=False)
        if getattr(self.backend, "gives_category", False):
            passage = await read(ref)
        else:
            passage = await self.categories.read(read, ref)
        await sync_to_async(self.ledger.save)(passage)
        segments = [s.ref for version in passage.versions for s in version.segments if s.ref]
        args = {
            "ref": passage.ref,
            "he": short_he_ref(passage.ref, passage.he_ref),
            "category": passage.category,
            **self.trail.came_from(passage.ref, *segments),
        }
        await self._event("read", args)
        return render(passage)

    async def _links(self, ref: str, work: str) -> str:
        links = await self.backend.links(ref, work=work)
        for link in links:
            self.trail.name(link.ref, link.he_ref)
        args = {
            "ref": ref,
            **({"work": work} if work else {}),
            "he": await sync_to_async(self.trail.he)(ref),
            **self.trail.came_from(ref),
            "hits": len(links),
        }
        await sync_to_async(self._step)("links", args, [(link.ref, None) for link in links])
        return render(links)

    async def _resolve(self, ref: str) -> str:
        if resolved := await self.backend.resolve(ref):
            return f"{resolved.ref} ({resolved.he_ref})"
        close = []
        try:
            close = await self.sefaria.suggest(ref)
        except Exception as exc:
            logger.warning("research run=%s suggest error=%s", self.run.id, type(exc).__name__)
        if not close:
            return "There is no such ref."
        return f"There is no such ref. {DATA_NOTICE}\nClose names: {'; '.join(close)}"

    async def _note(self, data: dict) -> ToolReply:
        try:
            parse_finding(data)
        except ReportError as exc:
            return ToolReply(str(exc), is_error=True)
        if len(self.run.notes) >= MAX_NOTES:
            said = "No room for more notes. Those you have are kept; go on without new ones."
            return ToolReply(said, is_error=True)
        self.run.notes.append(data)
        rows = ResearchRun.objects.filter(pk=self.run.pk)
        await sync_to_async(rows.update)(notes=self.run.notes)
        return ToolReply("Saved.")

    def _opened_by_line(self) -> tuple[dict, dict, int]:
        """The passages and the looks at links of each plan line, over every attempt."""
        passages, linked, unnamed = {}, {}, set()
        events = ResearchEvent.objects.filter(run_id=self.run.id, type__in=("read", "links"))
        for type_, args in events.values_list("type", "args"):
            line = args.get("planLine")
            if type_ == "links":
                linked[line] = linked.get(line, 0) + 1
            elif line:
                passages.setdefault(line, set()).add(args["ref"])
            else:
                unnamed.add(args["ref"])
        return passages, linked, len(unnamed)

    def _noted(self) -> list[str]:
        refs = []
        for note in self.run.notes:
            for item in note.get("items", []):
                refs += item.get("refs") or ([item["ref"]] if item.get("ref") else [])
        return refs

    def _gathered(self) -> tuple:
        """What the review's answer is made of: it asks the database."""
        opened = [ref for ref, _ in self.ledger.opened()]
        dropped = self.trail.unnoted(opened, self._noted())
        return (*self._opened_by_line(), dropped, self.trail.passed_over(opened))

    async def _review(self, data: dict) -> ToolReply:
        """Code says what was opened, the model judges. Any call is a review: what it sends is
        not checked, and nothing here requires a number of anything."""
        self._reviewed = True
        passages, linked, unnamed, dropped, never = await sync_to_async(self._gathered)()
        rows = ["Opened for each line of the plan:"]
        for number, step in enumerate(self.run.plan, start=1):
            opened, times = len(passages.get(number, ())), linked.get(number, 0)
            rows.append(
                f"{number}. {step.splitlines()[0]}: {opened} passage{'s' * (opened != 1)}, "
                f"links looked up {times} time{'s' * (times != 1)}."
            )
        if unnamed:
            rows.append(f"Opened with no plan_line: {unnamed}.")
        if dropped:
            rows.append(f"Opened, and in none of your notes: {'; '.join(dropped[:MAX_DROPPED])}.")
        if never:
            works = ", ".join(f"{work} ({n})" for work, n in never[:MAX_PASSED_OVER])
            rows.append(
                f"Found by your searches and never opened, by how often they came up: {works}."
            )
        rows.append(
            "\nThese are facts to judge by, not targets. If something you named as open or not "
            "looked for matters to the question, go on with it. When you judge the question "
            "covered, call submit_report."
            if self.budget.refusal() is None
            else "\nSubmit the report."
        )
        return ToolReply("\n".join(rows))

    async def _submit(self, data: dict) -> ToolReply:
        if self._accepted:
            return ToolReply("Already submitted.")
        try:
            report = parse(data)
        except ReportError as exc:
            await self._event("check")
            self._misshapen += 1
            again = ("Fix it and submit again.", "Fix only that and submit again.")
            tail = f" {again[self._misshapen - 1]}" if self._misshapen < MAX_REPORT_TRIES else ""
            return ToolReply(f"Not accepted: {exc}.{tail}", is_error=True)
        if self.review_required and not self._reviewed and self.budget.refusal() is None:
            self._reviewed = True  # asked once only
            # Kept: a run that ends before it is sent again still has a checked report
            held = (await sync_to_async(check)(report, self.ledger)).report
            if held.has_content:
                self._held = held
            kept = "Your report is kept. " if self._held else ""
            return ToolReply(REVIEW_FIRST.format(kept=kept), is_error=True)
        await self._event("check")
        checked = await sync_to_async(check)(report, self.ledger)
        await self._keep_check(checked)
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

    async def _keep_check(self, checked) -> None:
        """What a check changed, for the run's record."""
        self.run.checks.append({"replaced": checked.replaced, "problems": checked.problems})
        rows = ResearchRun.objects.filter(pk=self.run.pk)
        await sync_to_async(rows.update)(checks=self.run.checks)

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
        checked = await sync_to_async(check)(report, self.ledger)
        await self._keep_check(checked)
        self._accepted = checked.report
        return ToolReply("Accepted. Write nothing more.")
