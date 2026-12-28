"""
Works checked as absent from Sefaria's library: the only ones a report may call absent.

scripts/check_absent_works.py checks the list against Sefaria, so that it does not go stale.
"""

import json
from pathlib import Path

PATH = Path(__file__).parent / "prompts" / "absent_works.json"


def absent_works() -> list[dict]:
    """Each with its name in English ("en") and Hebrew ("he"), and "by" where that helps."""
    return json.loads(PATH.read_text(encoding="utf-8"))
