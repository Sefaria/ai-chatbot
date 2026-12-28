"""
The source ledger of one run: every passage it opened, in full.

A report may cite only what is here, and its quotes are checked against these texts.
Synchronous: call it through sync_to_async from async code.
"""

import re
from dataclasses import dataclass

from .backends.base import Passage
from .models import ResearchRun, ResearchSource

DEFAULT_BASE_URL = "https://www.sefaria.org"


@dataclass(frozen=True)
class OpenedVersion:
    version_title: str
    language: str
    text: str


@dataclass(frozen=True)
class Opened:
    """A cited ref as it was opened: its canonical form and the text of each version."""

    ref: str
    he_ref: str
    versions: list[OpenedVersion]
    category: str = ""


def ref_key(ref: str) -> str:
    """One spelling for "Berakhot 2a:3", "Berakhot.2a.3" and "Berakhot_2a.3"."""
    return " ".join(re.sub(r"[_.:]", " ", ref.replace("–", "-")).casefold().split())


_HEBREW_NUMBERS = tuple(
    zip(
        (400, 300, 200, 100, 90, 80, 70, 60, 50, 40, 30, 20, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1),
        "תשרקצפעסנמלכיטחזוהדגבא",
        strict=True,
    )
)


def _hebrew_number(number: int) -> str:
    """7 → ז׳, 26 → כ״ו, 15 → ט״ו (as hebrewNumber in the widget)."""
    letters = ""
    for value, letter in _HEBREW_NUMBERS:
        while number >= value:
            letters += letter
            number -= value
    letters = letters.replace("יה", "טו").replace("יו", "טז")
    return f"{letters[:-1]}״{letters[-1]}" if len(letters) > 1 else f"{letters}׳"


_NUMBER = r"\d+[ab]?"  # a section, or a folio and its side
_ADDRESS = rf"{_NUMBER}(?::{_NUMBER})*"


def _numerals(address: list[str]) -> str:
    """["8", "2"] → ח׳:ב׳, and a folio as Sefaria writes it: ["15a", "3"] → ט״ו א:ג׳."""
    return ":".join(
        _hebrew_number(int(part[:-1])) + (" א" if part[-1] == "a" else " ב")
        if part[-1] in "ab"
        else _hebrew_number(int(part))
        for part in address
    )


@dataclass(frozen=True)
class _Named:
    """A Hebrew name split by the address its ref has."""

    title: str  # the name before the address
    start: list[str]
    end: list[str]  # of a range, in full; else empty
    tail: list[str]  # of a range's end, from where it leaves the start


def _split_name(ref: str, he_ref: str) -> _Named | None:
    """`he_ref` split at `ref`'s address, or None when the two don't say the same one."""
    parsed = re.fullmatch(rf".+? ({_ADDRESS})(?:[-–]({_ADDRESS}))?", ref)
    if not parsed:
        return None
    start = parsed[1].split(":")
    first = f" {_numerals(start)}"
    if not parsed[2]:
        return _Named(he_ref.removesuffix(first), start, [], []) if he_ref.endswith(first) else None
    last = parsed[2].split(":")
    end = start[: max(len(start) - len(last), 0)] + last  # "8:1-3" ends at 8:3
    tail = next((end[i:] for i, (a, b) in enumerate(zip(start, end, strict=False)) if a != b), end)
    # The name's own dash is the one between two sides that fit: a title may have others
    for dash in re.finditer("-", he_ref):
        left, right = he_ref[: dash.start()], he_ref[dash.end() :]
        if left.endswith(first):
            title = left.removesuffix(first)
            if right in (f"{title} {_numerals(end)}", _numerals(tail)):
                return _Named(title, start, end, tail)
    return None


def short_he_ref(ref: str, he_ref: str) -> str:
    """A range's Hebrew name with its book named once: "... ח׳:א׳-ג׳". Any other as it came."""
    named = _split_name(ref, he_ref)
    if not (named and named.end):
        return he_ref
    return f"{named.title} {_numerals(named.start)}-{_numerals(named.tail)}"


def _segment_he(source: ResearchSource, segment_ref: str) -> str:
    """The Hebrew name of one segment, composed from its passage's name and its own address,
    or "" when the passage's name does not surely give it."""
    he_ref = source.he_ref
    below = re.fullmatch(rf"{re.escape(source.ref)}([ :])({_ADDRESS})", segment_ref)
    if he_ref and below:
        if below[1] == ":":  # the passage's ref ends in an address, which its name must too
            named = _split_name(source.ref, he_ref)
            sure = named is not None and not named.end
        else:  # a section with a name and no number, so its Hebrew name ends in none
            sure = not re.search("׳$|״.$", he_ref)
        return f"{he_ref}{below[1]}{_numerals(below[2].split(':'))}" if sure else ""
    # Else the segment's ref is the passage's with another address: a line of a range
    named = _split_name(source.ref, he_ref)
    parsed = re.fullmatch(rf"(.+?) ({_ADDRESS})", segment_ref)
    passage = re.fullmatch(rf"(.+?) {_ADDRESS}(?:[-–]{_ADDRESS})?", source.ref)
    if not (named and parsed and passage and ref_key(parsed[1]) == ref_key(passage[1])):
        return ""
    return f"{named.title} {_numerals(parsed[2].split(':'))}"


def _he_name(source: ResearchSource, segment_ref: str, end: str | None) -> str:
    """The Hebrew name of one segment, or of a range from it to number `end`, else "".
    The passage's name is never given to a part of it: parts would share a name."""
    if end is None and ref_key(segment_ref) == ref_key(source.ref):
        return short_he_ref(source.ref, source.he_ref)
    name = _segment_he(source, segment_ref)
    return f"{name}-{_hebrew_number(int(end))}" if name and end else name


def _with_earlier(new: list, earlier: list) -> list:
    """A later read may give less of a version: cut sooner, or the translation only where there
    is no source. What the model was shown before stays."""
    return [
        new[i]
        if i >= len(earlier) or (i < len(new) and len(new[i][1]) >= len(earlier[i][1]))
        else earlier[i]
        for i in range(max(len(new), len(earlier)))
    ]


def _by_line(source: ResearchSource) -> dict[str, tuple[str, str]]:
    """{line key: (segment ref, text)} of one stored version. A line with no ref of its own is
    the passage itself when it is alone, else its place in the passage."""
    passage, alone = ref_key(source.ref), len(source.segments) == 1
    return {
        ref_key(ref) or (passage if alone else f"{passage} #{i}"): (ref, text)
        for i, (ref, text) in enumerate(source.segments)
    }


_RANGE = re.compile(r"(.*[ :.])(\d+)[-–](\d+)")


def _span(ref: str) -> list[str]:
    """The keys of the lines "8:2-4" names; any other ref's own."""
    span = _RANGE.fullmatch(ref.strip())
    if not span:
        return [ref_key(ref)]
    return [ref_key(f"{span[1]}{n}") for n in range(int(span[2]), int(span[3]) + 1)][:200]


def _place(key: str) -> list[tuple]:
    """To put lines in the order of their addresses: 2 before 10, 15a before 15b."""
    parts = (re.fullmatch(r"#?(\d+)([ab]?)", part) or part for part in key.split())
    return [(1, 0, p) if isinstance(p, str) else (0, int(p[1]), p[2]) for p in parts]


def _with_text(versions: list[OpenedVersion]) -> list[OpenedVersion]:
    """Without a version that was given nothing of this place."""
    return [v for v in versions if v.text.strip()] or versions


class Ledger:
    def __init__(self, run: ResearchRun):
        self.run = run
        self._sources: list[ResearchSource] | None = None
        self._lines: list[tuple[ResearchSource, dict]] | None = None

    @property
    def base_url(self) -> str:
        return (self.run.sefaria_base_url or DEFAULT_BASE_URL).rstrip("/")

    def save(self, passage: Passage) -> None:
        for version in passage.versions:
            row = {
                "run": self.run,
                "ref": passage.ref,
                "version_title": version.version_title,
                "language": version.language,
            }
            earlier = ResearchSource.objects.filter(**row).values_list("segments", flat=True)
            segments = _with_earlier(
                [[s.ref, s.text] for s in version.segments], earlier.first() or []
            )
            ResearchSource.objects.update_or_create(
                **row,
                defaults={
                    "he_ref": passage.he_ref,
                    "text": "\n".join(text for _, text in segments if text),
                    "segments": segments,
                    # A later read that did not learn it keeps the one already stored.
                    **({"category": passage.category} if passage.category else {}),
                },
            )
        self._sources = self._lines = None
        self.run.sources_read = self.count()
        ResearchRun.objects.filter(pk=self.run.pk).update(sources_read=self.run.sources_read)

    def sources(self) -> list[ResearchSource]:
        if self._sources is None:
            self._sources = list(self.run.sources.order_by("opened_at", "id"))
        return self._sources

    def opened(self) -> list[tuple[str, str]]:
        """(ref, Hebrew ref) of each opened passage, in the order they were opened."""
        return list({s.ref: (s.ref, s.he_ref) for s in self.sources()}.values())

    def count(self) -> int:
        return len(self.opened())

    def lines(self) -> list[tuple[ResearchSource, dict]]:
        if self._lines is None:
            self._lines = [(source, _by_line(source)) for source in self.sources()]
        return self._lines

    def find(self, ref: str) -> Opened | None:
        """`ref` as an opened passage, a segment of one, or a range of its segments.

        The rule: each version of a ref holds, line by line in order, the longest text that any
        read of any passage showed of that line in that version.
        """
        key = ref_key(ref)
        if not key:
            return None
        passages = [s for s in self.sources() if key in (ref_key(s.ref), ref_key(s.he_ref))]
        if passages:
            # Its lines: those it was read with, those it names when it is a range, and those
            # under it that another read gave (the rest of a cut passage)
            own = [k for source, held in self.lines() if source in passages for k in held]
            under = tuple({f"{ref_key(s.ref)} " for s in passages})
            later = {k for _, held in self.lines() for k in held if k.startswith(under)}
            keys = [*own, *_span(passages[0].ref), *sorted(later, key=_place)]
        else:
            keys = _span(ref)
            if not all(any(k in held for _, held in self.lines()) for k in keys):
                return None
        keys = list(dict.fromkeys(keys))

        shown: dict[tuple[str, str], dict[str, str]] = {}  # (version, language) -> {key: text}
        for source, held in self.lines():
            for k in keys:
                if k in held:
                    texts = shown.setdefault((source.version_title, source.language), {})
                    if len(held[k][1]) >= len(texts.get(k, "")):
                        texts[k] = held[k][1]
        if not shown:
            return None
        versions = _with_text(
            [
                OpenedVersion(title, language, "\n".join(t for k in keys if (t := texts.get(k))))
                # The source before the translation, whichever was read first
                for (title, language), texts in sorted(shown.items(), key=lambda v: v[0][1] == "en")
            ]
        )

        if passages:
            name = passages[0].ref
            he_ref = next((short_he_ref(s.ref, s.he_ref) for s in passages if s.he_ref), "")
            category = next((s.category for s in passages if s.category), "")
        else:
            holders = [
                (source, held[keys[0]][0]) for source, held in self.lines() if keys[0] in held
            ]
            name = holders[0][1]
            span = _RANGE.fullmatch(ref.strip())
            end = span[3] if span else None
            # A line read twice (alone, in a page) takes the name of the read that has one
            named = (_he_name(source, name, end) for source, _ in holders)
            he_ref = next(filter(None, named), "")
            if end:
                name = f"{name}-{end}"
            category = next((s.category for s, _ in holders if s.category), "")
        return Opened(name, he_ref, versions, category)
