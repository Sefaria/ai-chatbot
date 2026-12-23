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

        matches = {}  # (version, language) -> (source, {key: (segment ref, text)})
        for source in self.sources():
            for segment_ref, text in source.segments:
                segment_key = ref_key(segment_ref)
                if segment_key in keys:
                    version = (source.version_title, source.language)
                    matches.setdefault(version, (source, {}))[1][segment_key] = (segment_ref, text)

        versions, name, he_ref, category = [], "", "", ""
        for (title, language), (source, segments) in matches.items():
            if len(segments) != len(set(keys)):
                continue
            versions.append(OpenedVersion(title, language, "\n".join(segments[k][1] for k in keys)))
            name, he_ref = segments[keys[0]][0], source.he_ref
            category = category or source.category
            if span:
                name = f"{name}-{span[3]}"
        return Opened(name, he_ref, versions, category) if versions else None
