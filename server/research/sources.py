"""
What research may search with, as each person chose it.

"pageindex" is the word search of the library backend (DEEP_RESEARCH_BACKEND; the name is the
API's, also when that backend is the Sefaria API). The others are Sefaria's own tools. Reading,
browsing, links and resolving are not a choice: they always come from the backend.
"""

from .models import ResearchPreference

WORDS, MEANING, TOPICS, DICTIONARIES = "pageindex", "semantic", "topics", "dictionaries"
SOURCES = (WORDS, MEANING, TOPICS, DICTIONARIES)
SEARCHES = (WORDS, MEANING)  # at least one stays on


def enabled(stored) -> tuple[str, ...]:
    """The sources a stored list stands for. Empty, as on an old row, means all of them."""
    return tuple(s for s in SOURCES if s in (stored or ())) or SOURCES


def preference(owner_ids: list[str]) -> tuple[str, ...]:
    rows = ResearchPreference.objects.filter(user_id__in=owner_ids).order_by("-updated_at")
    return enabled(rows.values_list("sources", flat=True).first())


def save_preference(user_id: str, chosen: list[str]) -> None:
    ResearchPreference.objects.update_or_create(
        user_id=user_id, defaults={"sources": list(enabled(chosen))}
    )


def as_flags(names: tuple[str, ...]) -> dict[str, bool]:
    return {source: source in names for source in SOURCES}
