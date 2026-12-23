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


def _section_he(source: ResearchSource, section: str) -> str:
    """The Hebrew name of `section`, when the opened passage's name tells it, else ""."""
    key = ref_key(section)
    if key == ref_key(source.ref):
        return source.he_ref
    # A range of lines inside it: its name is the section's, then ":ז׳-ט׳"
    within = re.fullmatch(r"(.*):\d+[-–]\d+", source.ref)
    if within and key == ref_key(within[1]):
        name, _, last = source.he_ref.rpartition(":")
        if re.search("[-–]", last):
            return name
    return ""


def _he_name(source: ResearchSource, segment_ref: str, end: str | None) -> str:
    """The Hebrew name of one segment, or of a range from it to number `end`, else "".
    The passage's name is never given to a part of it: parts would share a name."""
    if end is None and ref_key(segment_ref) == ref_key(source.ref):
        return source.he_ref
    section, _, number = segment_ref.rpartition(":")
    if not (section and number.isdigit()):
        return ""
    first = _hebrew_number(int(number))
    if ref_key(segment_ref) == ref_key(source.ref):
        # A range from a line read alone: its name, when that ends with the line's number
        name = source.he_ref if source.he_ref.rpartition(":")[2] == first else ""
    else:
        name = _section_he(source, section)
        name = f"{name}:{first}" if name else ""
    return f"{name}-{_hebrew_number(int(end))}" if name and end else name


class Ledger:
    def __init__(self, run: ResearchRun):
        self.run = run
        self._sources: list[ResearchSource] | None = None

    @property
    def base_url(self) -> str:
        return (self.run.sefaria_base_url or DEFAULT_BASE_URL).rstrip("/")

    def save(self, passage: Passage) -> None:
        for version in passage.versions:
            ResearchSource.objects.update_or_create(
                run=self.run,
                ref=passage.ref,
                version_title=version.version_title,
                language=version.language,
                defaults={
                    "he_ref": passage.he_ref,
                    "text": version.text,
                    "segments": [[s.ref, s.text] for s in version.segments],
                    # A later read that did not learn it keeps the one already stored.
                    **({"category": passage.category} if passage.category else {}),
                },
            )
        self._sources = None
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

    def find(self, ref: str) -> Opened | None:
        """`ref` as an opened passage, a segment of one, or a range of its segments."""
        key = ref_key(ref)
        if not key:
            return None
        passages = [s for s in self.sources() if key in (ref_key(s.ref), ref_key(s.he_ref))]
        if passages:
            versions = [OpenedVersion(s.version_title, s.language, s.text) for s in passages]
            category = next((s.category for s in passages if s.category), "")
            return Opened(passages[0].ref, passages[0].he_ref, versions, category)

        span = re.fullmatch(r"(.*[ :.])(\d+)[-–](\d+)", ref.strip())
        if span:
            wanted = [f"{span[1]}{n}" for n in range(int(span[2]), int(span[3]) + 1)][:200]
        else:
            wanted = [ref]
        keys = [ref_key(w) for w in wanted]

        matches = {}  # (version, language) -> (sources by key, {key: (segment ref, text)})
        for source in self.sources():
            for segment_ref, text in source.segments:
                segment_key = ref_key(segment_ref)
                if segment_key in keys:
                    version = (source.version_title, source.language)
                    holders, texts = matches.setdefault(version, ({}, {}))
                    holders.setdefault(segment_key, []).append(source)
                    texts[segment_key] = (segment_ref, text)

        versions, name, he_ref, category = [], "", "", ""
        for (title, language), (holders, segments) in matches.items():
            if len(segments) != len(set(keys)):
                continue
            versions.append(OpenedVersion(title, language, "\n".join(segments[k][1] for k in keys)))
            name = segments[keys[0]][0]
            # A line read twice (alone, in a page) takes the name of the read that has one
            for source in holders[keys[0]]:
                he_ref = he_ref or _he_name(source, name, span[3] if span else None)
                category = category or source.category
            if span:
                name = f"{name}-{span[3]}"
        return Opened(name, he_ref, versions, category) if versions else None
