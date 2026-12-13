"""Dataset schema for the competitive benchmark: one question, a persona tag, a beginner flag and a rubric.

Rubrics describe what a good answer must and must not do. They never hold gold answer text.
"""

import json
from dataclasses import dataclass
from pathlib import Path

PERSONAS = frozenset(
    {"beginner", "knowledgeable", "source_linking", "sensitive", "follow_up"}
)


@dataclass(frozen=True)
class Question:
    id: str
    question: str
    persona: str
    beginner: bool
    rubric: tuple[str, ...]

    def __post_init__(self):
        if not self.id or not self.question.strip():
            raise ValueError("question needs a non-empty id and text")
        if self.persona not in PERSONAS:
            raise ValueError(f"unknown persona {self.persona!r} for {self.id}")
        if not self.rubric or not all(item.strip() for item in self.rubric):
            raise ValueError(f"{self.id} needs a non-empty rubric")


def parse_question(row: dict) -> Question:
    missing = {"id", "question", "persona", "beginner", "rubric"} - row.keys()
    if missing:
        raise ValueError(f"row {row.get('id', '?')} is missing {sorted(missing)}")
    for name in ("id", "question", "persona"):
        if not isinstance(row[name], str):
            raise ValueError(f"row {row['id']!r}: {name} must be a string")
    rubric = row["rubric"]
    if not isinstance(rubric, list) or not all(
        isinstance(item, str) for item in rubric
    ):
        raise ValueError(f"{row['id']}: rubric must be a list of strings")
    if not isinstance(row["beginner"], bool):
        raise ValueError(f"{row['id']}: beginner must be true or false")
    return Question(
        id=row["id"],
        question=row["question"],
        persona=row["persona"],
        beginner=row["beginner"],
        rubric=tuple(row["rubric"]),
    )


def load_dataset(path: Path) -> list[Question]:
    questions = [
        parse_question(json.loads(line))
        for line in Path(path).read_text().splitlines()
        if line.strip()
    ]
    ids = [q.id for q in questions]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate question ids in dataset")
    return questions
