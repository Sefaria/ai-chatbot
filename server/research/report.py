"""
The research report: its shape, the checks on it, and its Markdown form.

The model hands in a title and items that cite refs. parse() accepts exactly that shape;
check() keeps only what the run's ledger bears out; sources and links are built here, from
opened refs, and never taken from the model.
"""

import math
import re
from dataclasses import asdict, dataclass, field
from typing import ClassVar
from urllib.parse import quote as url_quote

from django.utils import timezone

from .ledger import Ledger, Opened, ref_key
from .quotes import found, inline_quotes, plain_text

MAX_TITLE_CHARS = 200
MAX_TEXT_CHARS = 4000
MAX_REF_CHARS = 500
MAX_REFS = 20
MAX_ITEMS = 40
MAX_SECTIONS = 20
ASSISTANT = "assistant"


@dataclass
class Claim:
    kind: ClassVar[str] = "claim"
    text: str
    refs: list[str]


@dataclass
class Synthesis:
    """The assistant's own drawing together of passages."""

    kind: ClassVar[str] = "synthesis"
    text: str
    refs: list[str]


@dataclass
class Quote:
    kind: ClassVar[str] = "quote"
    text: str
    ref: str
    translation: str = ""
    translated_by: str = ""


Item = Claim | Synthesis | Quote


@dataclass
class Finding:
    heading: str
    items: list[Item]


@dataclass
class Position:
    holder: str
    text: str
    refs: list[str]


@dataclass
class Disagreement:
    topic: str
    positions: list[Position]


@dataclass
class Source:
    ref: str
    he: str
    url: str
    version: str
    language: str


@dataclass
class Report:
    title: str
    short_answer: list[Item] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    disagreements: list[Disagreement] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)
    lang: str = "en"
    sources: list[Source] = field(default_factory=list)
    partial: bool = False
    partial_reason: str | None = None
    stats: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        def items(values):
            return [{"kind": item.kind, **asdict(item)} for item in values]

        return {
            **asdict(self),
            "short_answer": items(self.short_answer),
            "findings": [{"heading": f.heading, "items": items(f.items)} for f in self.findings],
        }


# --- Parsing what the model hands in ---


class ReportError(ValueError):
    """The report is not in the expected shape."""


def _object(value, where: str, required: tuple, optional: tuple = ()) -> dict:
    if not isinstance(value, dict):
        raise ReportError(f"{where} must be an object")
    if missing := [k for k in required if k not in value]:
        raise ReportError(f"{where} lacks {', '.join(missing)}")
    if unknown := [k for k in value if k not in required + optional]:
        raise ReportError(f"{where} has unknown fields: {', '.join(map(str, unknown))}")
    return value


def _string(value, where: str, limit: int = MAX_TEXT_CHARS, empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or not (empty or value.strip()):
        raise ReportError(f"{where} must be text of at most {limit} characters")
    return value.strip()


def _list(value, where: str, limit: int) -> list:
    if not isinstance(value, list) or len(value) > limit:
        raise ReportError(f"{where} must be a list of at most {limit}")
    return value


def _refs(value, where: str) -> list[str]:
    return [_string(ref, where, MAX_REF_CHARS) for ref in _list(value, where, MAX_REFS)]


def _item(value, where: str) -> Item:
    kind = value.get("kind") if isinstance(value, dict) else None
    if kind == "quote":
        _object(value, where, ("kind", "text", "ref"), ("translation", "translated_by"))
        return Quote(
            _string(value["text"], f"{where}.text"),
            _string(value["ref"], f"{where}.ref", MAX_REF_CHARS),
            _string(value.get("translation", ""), f"{where}.translation", empty=True),
        )
    if kind in ("claim", "synthesis"):
        _object(value, where, ("kind", "text", "refs"))
        cls = Claim if kind == "claim" else Synthesis
        return cls(_string(value["text"], f"{where}.text"), _refs(value["refs"], f"{where}.refs"))
    raise ReportError(f"{where}.kind must be claim, quote or synthesis")


def _items(value, where: str) -> list[Item]:
    return [_item(v, f"{where}[{i}]") for i, v in enumerate(_list(value, where, MAX_ITEMS))]


def parse_finding(value, where: str = "finding") -> Finding:
    _object(value, where, ("heading", "items"))
    return Finding(
        _string(value["heading"], f"{where}.heading", MAX_TITLE_CHARS),
        _items(value["items"], f"{where}.items"),
    )


def _disagreement(value, where: str) -> Disagreement:
    _object(value, where, ("topic", "positions"))
    positions = []
    for i, p in enumerate(_list(value["positions"], f"{where}.positions", MAX_SECTIONS)):
        at = f"{where}.positions[{i}]"
        _object(p, at, ("holder", "text", "refs"))
        positions.append(
            Position(
                _string(p["holder"], f"{at}.holder", MAX_TITLE_CHARS),
                _string(p["text"], f"{at}.text"),
                _refs(p["refs"], f"{at}.refs"),
            )
        )
    return Disagreement(_string(value["topic"], f"{where}.topic", MAX_TITLE_CHARS), positions)


def parse(value) -> Report:
    _object(value, "report", ("title", "short_answer", "findings"), ("disagreements", "not_found"))
    findings = _list(value["findings"], "findings", MAX_SECTIONS)
    disagreements = _list(value.get("disagreements", []), "disagreements", MAX_SECTIONS)
    return Report(
        title=_string(value["title"], "title", MAX_TITLE_CHARS),
        short_answer=_items(value["short_answer"], "short_answer"),
        findings=[parse_finding(f, f"findings[{i}]") for i, f in enumerate(findings)],
        disagreements=[
            _disagreement(d, f"disagreements[{i}]") for i, d in enumerate(disagreements)
        ],
        not_found=[
            _string(entry, "not_found")
            for entry in _list(value.get("not_found", []), "not_found", MAX_ITEMS)
        ],
    )


# --- Checking against the ledger ---

_NOT_FOUND_PREFIX = {
    "en": "Not found in these searches: ",
    "he": "לא נמצא בחיפושים אלה: ",
}
_SPEAKS_OF_SEARCHES = re.compile(r"these searches|בחיפושים (ה)?אל[הו]", re.I)


@dataclass
class Checked:
    report: Report
    problems: list[str]  # for the model's one repair; `report` is already clean without it


def ref_url(base_url: str, ref: str) -> str:
    """The Sefaria address of a ref: Mishnah_Berakhot.1.1."""
    address = re.fullmatch(r"(.*?) (\d\S*)", ref)
    path = f"{address[1]}.{address[2].replace(':', '.')}" if address else ref
    return f"{base_url}/{url_quote(path.replace(' ', '_'), safe='_.,-')}"


def _related(a: str, b: str) -> bool:
    """The same ref, or one is a part of the other."""
    return a == b or a.startswith(b + " ") or b.startswith(a + " ")


def _in_any(text: str, opened: list[Opened]) -> bool:
    return any(found(text, version.text) for o in opened for version in o.versions)


class _Checker:
    def __init__(self, ledger: Ledger, items: list[Item]):
        self.ledger = ledger
        self.problems: list[str] = []
        self.cited: dict[str, tuple[Opened, int]] = {}  # ref -> (passage, version used)

        # Refs whose only quotes failed support nothing.
        passed, failed = set(), set()
        for item in items:
            if isinstance(item, Quote):
                opened = ledger.find(item.ref)
                ok = opened and _in_any(plain_text(item.text), [opened])
                (passed if ok else failed).add(ref_key(opened.ref if opened else item.ref))
        self.unsupported = {f for f in failed if not any(_related(f, p) for p in passed)}

    def _cite(self, opened: Opened, quoted: int | None = None) -> str:
        """Note a source; the version a quote was found in is the one listed."""
        if quoted is not None or opened.ref not in self.cited:
            self.cited[opened.ref] = (opened, quoted or 0)
        return opened.ref

    def _supported(self, text: str, refs: list[str]) -> list[Opened]:
        """The passages a statement rests on; none when it must be removed."""
        opened = []
        for ref in refs:
            if passage := self.ledger.find(ref):
                opened.append(passage)
            else:
                self.problems.append(f"{ref} was not opened in this research.")
        name = f'"{text[:80]}"'
        if not opened:
            self.problems.append(f"Removed {name}: it cites no passage opened in this research.")
        elif all(any(_related(ref_key(o.ref), u) for u in self.unsupported) for o in opened):
            self.problems.append(f"Removed {name}: it rests only on a quote that was removed.")
            return []
        elif bad := [span for span in inline_quotes(text) if not _in_any(span, opened)]:
            self.problems.append(
                f'Removed {name}: "{bad[0][:80]}" is not word for word in its passages.'
            )
            return []
        return opened

    def item(self, item: Item) -> Item | None:
        text = plain_text(item.text)
        if not isinstance(item, Quote):
            opened = self._supported(text, item.refs)
            refs = [self._cite(o) for o in opened]
            return type(item)(text, list(dict.fromkeys(refs))) if refs else None

        opened = self.ledger.find(item.ref)
        versions = opened.versions if opened else []
        used = next((i for i, v in enumerate(versions) if found(text, v.text)), None)
        if used is None:
            self.problems.append(
                f"Removed a quote from {item.ref}: it is not word for word in a passage "
                "opened in this research."
            )
            return None
        translation = plain_text(item.translation)
        translated_by = ""
        if translation:
            translated_by = next(
                (v.version_title for v in versions if found(translation, v.text)), ASSISTANT
            )
        return Quote(text, self._cite(opened, used), translation, translated_by)

    def items(self, items: list[Item]) -> list[Item]:
        return [kept for item in items if (kept := self.item(item))]

    def disagreement(self, disagreement: Disagreement) -> Disagreement | None:
        positions = []
        for position in disagreement.positions:
            text = plain_text(position.text)
            if opened := self._supported(text, position.refs):
                positions.append((plain_text(position.holder), text, opened))
        if len(positions) < 2:
            self.problems.append(
                f'Removed the disagreement "{disagreement.topic[:80]}": it needs two positions, '
                "each with an opened ref."
            )
            return None
        return Disagreement(
            plain_text(disagreement.topic),
            [Position(h, t, [self._cite(o) for o in opened]) for h, t, opened in positions],
        )

    def sources(self) -> list[Source]:
        return [_source(self.ledger, opened, version) for opened, version in self.cited.values()]


def _source(ledger: Ledger, opened: Opened, version: int = 0) -> Source:
    return Source(
        opened.ref,
        opened.he_ref,
        ref_url(ledger.base_url, opened.ref),
        opened.versions[version].version_title,
        opened.versions[version].language,
    )


def _minutes(ledger: Ledger) -> int:
    started = ledger.run.started_at
    return math.ceil((timezone.now() - started).total_seconds() / 60) if started else 0


def check(report: Report, ledger: Ledger) -> Checked:
    every_item = report.short_answer + [i for f in report.findings for i in f.items]
    checker = _Checker(ledger, every_item)
    lang = ledger.run.language

    short_answer = checker.items(report.short_answer)
    findings = [
        Finding(plain_text(f.heading), items)
        for f in report.findings
        if (items := checker.items(f.items))
    ]
    disagreements = [d for d in map(checker.disagreement, report.disagreements) if d]
    not_found = [
        entry
        if _SPEAKS_OF_SEARCHES.search(entry)
        else _NOT_FOUND_PREFIX.get(lang, _NOT_FOUND_PREFIX["en"]) + entry
        for entry in map(plain_text, report.not_found)
    ]
    sources = checker.sources()
    clean = Report(
        title=plain_text(report.title),
        short_answer=short_answer,
        findings=findings,
        disagreements=disagreements,
        not_found=not_found,
        lang=lang,
        sources=sources,
        partial=report.partial,
        partial_reason=report.partial_reason,
        stats={"sources": len(sources), "minutes": _minutes(ledger)},
    )
    return Checked(clean, list(dict.fromkeys(checker.problems)))


def partial(ledger: Ledger, findings: list[Finding], reason: str) -> Report:
    """What can be said of an unfinished run, without a model call.

    `reason` is "stopped", "limit" or "failed". With no finding that holds, the report lists
    the passages that were opened.
    """
    report = check(
        Report(
            title=ledger.run.question[:MAX_TITLE_CHARS],
            findings=findings,
            partial=True,
            partial_reason=reason,
        ),
        ledger,
    ).report
    if not report.sources:
        report.sources = [_source(ledger, ledger.find(ref)) for ref, _ in ledger.opened()]
        report.stats["sources"] = len(report.sources)
    return report


# --- Markdown, for chat history ---

_WORDS = {
    "en": {
        "short_answer": "Short answer",
        "disagreements": "Disagreements",
        "not_found": "Not found in these searches",
        "sources": "Sources",
        "partial": "Partial report: the research did not finish.",
        "synthesis": "The assistant's synthesis",
        "translation_own": "Translation by the assistant",
        "translation": "Translation",
    },
    "he": {
        "short_answer": "תשובה קצרה",
        "disagreements": "מחלוקות",
        "not_found": "מה לא נמצא בחיפושים אלה",
        "sources": "מקורות",
        "partial": "דוח חלקי: המחקר לא הושלם.",
        "synthesis": "סיכום של העוזר",
        "translation_own": "תרגום של העוזר",
        "translation": "תרגום",
    },
}


def _md(text: str) -> str:
    """Text as Markdown that renders as itself: one line, no markup, HTML or bare links."""
    text = " ".join(text.split())
    text = re.sub(r"([\\`*_\[\]#|~@]|:(?=//))", r"\\\1", text)
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"(?i)\b(www)\.", r"\1\\.", text)
    text = re.sub(r"^([-+=])", r"\\\1", text)
    return re.sub(r"^(\d+)([.)])", r"\1\\\2", text)


def to_markdown(report: Report) -> str:
    """The report as one chat message, using only what the widget renders."""
    words = _WORDS.get(report.lang, _WORDS["en"])
    sources = {s.ref: s for s in report.sources}

    def link(ref: str) -> str:
        source = sources[ref]
        label = source.he if report.lang == "he" and source.he else source.ref
        return f"[{_md(label)}]({source.url})"

    def links(refs: list[str]) -> str:
        return "(" + ", ".join(map(link, refs)) + ")"

    def item(value: Item) -> str:
        if isinstance(value, Quote):
            block = f"> {_md(value.text)}\n>\n> {link(value.ref)}"
            if value.translation:
                label = (
                    words["translation_own"]
                    if value.translated_by == ASSISTANT
                    else f"{words['translation']} ({_md(value.translated_by)})"
                )
                block += f"\n\n*{label}:* {_md(value.translation)}"
            return block
        label = f"*{words['synthesis']}:* " if isinstance(value, Synthesis) else ""
        return f"{label}{_md(value.text)} {links(value.refs)}"

    blocks = [f"# {_md(report.title)}"]
    if report.partial:
        blocks.append(f"*{words['partial']}*")
    if report.short_answer:
        blocks += [f"## {words['short_answer']}", *map(item, report.short_answer)]
    for finding in report.findings:
        blocks += [f"## {_md(finding.heading)}", *map(item, finding.items)]
    if report.disagreements:
        blocks.append(f"## {words['disagreements']}")
        for disagreement in report.disagreements:
            blocks.append(f"### {_md(disagreement.topic)}")
            blocks.append(
                "\n".join(
                    f"- **{_md(p.holder)}**: {_md(p.text)} {links(p.refs)}"
                    for p in disagreement.positions
                )
            )
    if report.not_found:
        blocks.append(f"## {words['not_found']}")
        blocks.append("\n".join(f"- {_md(entry)}" for entry in report.not_found))
    if report.sources:
        blocks.append(f"## {words['sources']}")
        blocks.append("\n".join(f"- {link(s.ref)}, {_md(s.version)}" for s in report.sources))
    return "\n\n".join(blocks)
