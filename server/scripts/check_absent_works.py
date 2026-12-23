#!/usr/bin/env python3
"""
Print each work on the research's "not in Sefaria's library" list that Sefaria now has.

Run by hand (it needs the network): python3 server/scripts/check_absent_works.py
Exits 1 when a title in Sefaria's index holds a listed name.
"""

import json
import sys
import urllib.request
from pathlib import Path

LIST = Path(__file__).parent.parent / "research" / "prompts" / "absent_works.json"
INDEX = "https://www.sefaria.org/api/index"


def titles(node):
    if isinstance(node, list):
        for child in node:
            yield from titles(child)
    elif isinstance(node, dict):
        if "title" in node:
            yield node["title"], node.get("heTitle", "")
        yield from titles(node.get("contents", []))


def main() -> int:
    request = urllib.request.Request(INDEX, headers={"User-Agent": "absent-works-check"})
    with urllib.request.urlopen(request, timeout=60) as response:
        index = list(titles(json.load(response)))
    if not index:
        print("The index gave no titles: nothing was checked.")
        return 2
    works = json.loads(LIST.read_text(encoding="utf-8"))
    found = [
        f"{work['en']}: {en} ({he})"
        for work in works
        for en, he in index
        if work["en"].casefold() in en.casefold() or work["he"] in he
    ]
    print("\n".join(found) or f"None of the {len(works)} listed works is in {len(index)} titles.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
