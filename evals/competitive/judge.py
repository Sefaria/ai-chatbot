"""Rubric judge interface, blind to which product answered.

A Judge sees the question, the rubric and answer text only. Product names are scrubbed from the
text, ids are random labels, and the order is shuffled, so a verdict cannot depend on the vendor.
"""

import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .adapters import Answer
from .schema import Question

_PRODUCT_NAMES = re.compile(
    r"\b(sefaria|library assistant|claude|anthropic|gemini|bard|google|chatgpt|gpt-?\d*[\w.-]*|openai)\b",
    re.IGNORECASE,
)
_URL = r"https?://[^\s<>\"')\]]+"
_SCRUB = re.compile(rf"(?P<url>{_URL})|{_PRODUCT_NAMES.pattern}", re.IGNORECASE)
REDACTED = "[product]"


@dataclass(frozen=True)
class BlindItem:
    label: str
    question: str
    rubric: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class Verdict:
    items: tuple[bool, ...]  # one pass/fail per rubric item, in rubric order

    @property
    def score(self) -> float:
        return sum(self.items) / len(self.items)


class Judge(Protocol):
    def __call__(self, item: BlindItem) -> Verdict: ...


def scrub(text: str) -> str:
    """Hide product names in prose but leave URLs intact so the judge keeps the links.

    This is best-effort: LA answers can still be identified by their markup (response-link and
    response-quote spans), so blindness is partial for LA versus Claude.
    """
    return _SCRUB.sub(lambda m: m.group("url") or REDACTED, text)


def blind(
    question: Question, answers: list[Answer], seed: int
) -> tuple[list[BlindItem], dict[str, str]]:
    """Return shuffled blind items and the secret label -> product key (kept out of the judge's reach)."""
    order = list(answers)
    random.Random(seed).shuffle(order)
    items, key = [], {}
    for i, a in enumerate(order):
        label = f"answer-{i + 1}"
        key[label] = a.product
        items.append(
            BlindItem(label, question.question, question.rubric, scrub(a.text))
        )
    return items, key


def judge_question(
    question: Question,
    answers: list[Answer],
    judge: Callable[[BlindItem], Verdict],
    seed: int = 0,
) -> dict[str, Verdict]:
    """Judge every product's answer to one question and return verdicts keyed by product."""
    items, key = blind(question, answers, seed)
    verdicts: dict[str, Verdict] = {}
    for item in items:
        verdict = judge(item)
        if len(verdict.items) != len(question.rubric):
            raise ValueError(
                f"judge returned {len(verdict.items)} verdicts for {len(question.rubric)} rubric items"
            )
        verdicts[key[item.label]] = verdict
    return verdicts
