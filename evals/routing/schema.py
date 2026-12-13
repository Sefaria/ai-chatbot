"""Eval schema for the cheap routes: router labels and translation cases.

Cases are collected by people (see README.md); nothing here invents data. Loaders validate only.
`translation_cases` rows expose the fields the existing translation scorer
(`scorers/llm_scorers/sefaria_translation_scorer.py`) fills into its prompt: query, page_url, summary.
"""

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

ROUTES = ("discovery", "translation", "other")
ROUTER_TARGET = 150
TRANSLATION_SUBTYPES = frozenset(
    {"ref_only", "inline_text", "definition", "other_language"}
)
LANGUAGE_CODE = re.compile(
    r"[a-z]{2,3}"
)  # ISO 639 code: the answer may be in any language


def _require(row: dict, fields: set[str]):
    missing = fields - row.keys()
    if missing:
        raise ValueError(f"row {row.get('id', '?')} is missing {sorted(missing)}")


def _check_flag(row: dict, name: str) -> bool:
    value = row.get(name, False)
    if not isinstance(value, bool):
        raise ValueError(f"{row['id']}: {name} must be true or false")
    return value


@dataclass(frozen=True)
class RouterCase:
    id: str
    message: str
    route: str
    prior_assistant_turn: str | None = None
    example: bool = False

    def __post_init__(self):
        if not self.id or not self.message.strip():
            raise ValueError("router case needs a non-empty id and message")
        if self.route not in ROUTES:
            raise ValueError(f"unknown route {self.route!r} for {self.id}")


@dataclass(frozen=True)
class TranslationCase:
    id: str
    query: str
    subtype: str
    expected_language: str
    has_published_translation: bool
    page_url: str = ""
    summary: str = ""
    notes: str = ""
    example: bool = False

    def __post_init__(self):
        if not self.id or not self.query.strip():
            raise ValueError("translation case needs a non-empty id and query")
        if self.subtype not in TRANSLATION_SUBTYPES:
            raise ValueError(f"unknown subtype {self.subtype!r} for {self.id}")
        if not isinstance(self.expected_language, str) or not LANGUAGE_CODE.fullmatch(
            self.expected_language
        ):
            raise ValueError(
                f"unknown language {self.expected_language!r} for {self.id}"
            )

    def scorer_input(self) -> dict[str, str]:
        """The fields the translation scorer prompt needs (the response comes from the run)."""
        return {"query": self.query, "page_url": self.page_url, "summary": self.summary}


def parse_router_case(row: dict) -> RouterCase:
    _require(row, {"id", "message", "route"})
    return RouterCase(
        id=row["id"],
        message=row["message"],
        route=row["route"],
        prior_assistant_turn=row.get("prior_assistant_turn"),
        example=_check_flag(row, "example"),
    )


def parse_translation_case(row: dict) -> TranslationCase:
    _require(
        row,
        {"id", "query", "subtype", "expected_language", "has_published_translation"},
    )
    return TranslationCase(
        id=row["id"],
        query=row["query"],
        subtype=row["subtype"],
        expected_language=row["expected_language"],
        has_published_translation=_check_flag(row, "has_published_translation"),
        page_url=row.get("page_url", ""),
        summary=row.get("summary", ""),
        notes=row.get("notes", ""),
        example=_check_flag(row, "example"),
    )


def _load(path: Path, parse):
    cases = [
        parse(json.loads(line))
        for line in Path(path).read_text().splitlines()
        if line.strip()
    ]
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case ids in dataset")
    return cases


def load_router_cases(path: Path) -> list[RouterCase]:
    return _load(path, parse_router_case)


def load_translation_cases(path: Path) -> list[TranslationCase]:
    return _load(path, parse_translation_case)


def route_counts(cases: list[RouterCase]) -> dict[str, int]:
    counts = Counter(c.route for c in cases)
    return {route: counts.get(route, 0) for route in ROUTES}


def router_target_gap(cases: list[RouterCase]) -> int:
    """How many more router cases are needed to reach the 150-item target (0 when met)."""
    return max(0, ROUTER_TARGET - len(cases))
