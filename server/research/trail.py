"""
What each step of a run found, so that its events can say what led to what.

The events' args hold only refs, names and counts, never a result's text: enough to draw the
whole research as a map. Synchronous where the ledger is asked: call through sync_to_async.
"""

import re

from .ledger import Ledger, ref_key, short_he_ref
from .models import ResearchEvent

TOP = 8  # results an event names
# The address at a ref's end: "25:1" of "Guide, Part 2 25:1", "2a" of "Berakhot 2a"
_ADDRESS = re.compile(r" \d+[ab]?([:.]\d+[ab]?)*([-–]\d+[ab]?([:.]\d+)*)?$")


def _keys(ref: str) -> list[str]:
    """The ref's key, or the key of each segment of a range."""
    span = re.fullmatch(r"(.*[ :.])(\d+)[-–](\d+)", ref.strip())
    if not span:
        return [ref_key(ref)]
    return [ref_key(f"{span[1]}{n}") for n in range(int(span[2]), int(span[3]) + 1)][:200]


def _within(part: str, whole: str) -> bool:
    # Without a number `whole` is a book, and a book found is not every place in it
    return part.startswith(whole + " ") and any(c.isdigit() for c in whole)


class Trail:
    def __init__(self, ledger: Ledger):
        self.ledger = ledger
        self._steps: list[tuple[int, str, dict[str, list[str]]]] = []
        self._he: dict[str, str] = {}
        self._resumed = False
        self._refs: dict[str, str] = {}  # a key's ref, as a step gave it

    def load(self, run_id) -> None:
        """An earlier attempt's events. They name only the top results, so after it a ref
        that no step is known to have given is not called the model's own."""
        events = ResearchEvent.objects.filter(run_id=run_id).values_list("seq", "type", "args")
        for seq, type_, args in events:
            self._resumed = True
            self.found(seq, type_, [(r["ref"], r.get("by")) for r in args.get("results", [])])

    def found(self, seq: int, type_: str, results: list[tuple[str, list | None]]) -> None:
        keys = {key: by or [] for ref, by in results for key in _keys(ref)}
        self._steps.append((seq, type_, keys))
        self._refs.update({key: ref for ref, _ in results for key in _keys(ref)})

    def unnoted(self, opened: list[str], noted: list[str]) -> list[str]:
        """The opened passages that no note cites, whole or in part."""
        cited = {key for ref in noted for key in _keys(ref)}

        def is_cited(ref: str) -> bool:
            return any(
                key == c or _within(c, key) or _within(key, c) for key in _keys(ref) for c in cited
            )

        return [ref for ref in opened if not is_cited(ref)]

    def passed_over(self, opened: list[str]) -> list[tuple[str, int]]:
        """The works searches found and no passage of which was opened, the most found first."""
        read = {ref_key(_ADDRESS.sub("", ref)) for ref in opened}
        found: dict[str, int] = {}
        for _, type_, keys in self._steps:
            if type_ == "search":
                for key in keys:
                    work = _ADDRESS.sub("", self._refs[key])
                    if ref_key(work) not in read:
                        found[work] = found.get(work, 0) + 1
        return sorted(found.items(), key=lambda item: (-item[1], item[0]))

    def name(self, ref: str, he: str) -> None:
        if he:
            self._he[ref_key(ref)] = short_he_ref(ref, he)

    def he(self, ref: str) -> str:
        if he := self._he.get(ref_key(ref)):
            return he
        opened = self.ledger.find(ref)
        return opened.he_ref if opened else ""

    def named(self, ref: str, **fields) -> dict:
        he = self.he(ref)
        return {"ref": ref, **({"he": he} if he else {}), **fields}

    def came_from(self, *refs: str) -> dict:
        """{"from": the first step that gave one of these, or None when the model opened it
        directly}; {} when an earlier attempt leaves that unknown."""
        wanted = {key for ref in refs for key in _keys(ref)}
        for seq, type_, keys in sorted(self._steps, key=lambda step: step[0]):
            matches = [
                by
                for key, by in keys.items()
                if key in wanted or any(_within(key, w) or _within(w, key) for w in wanted)
            ]
            if matches:
                by = list(dict.fromkeys(name for names in matches for name in names))
                return {"from": {"seq": seq, "type": type_, **({"by": by} if by else {})}}
        return {} if self._resumed else {"from": None}
