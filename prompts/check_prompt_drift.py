"""Compare the repo prompt text with the live Braintrust text.

Exits 1 and names each drifted prompt when they differ. Needs BRAINTRUST_API_KEY.
Fix drift with prompts/sync_from_braintrust.py (live is newer) or by pushing the repo text.
"""

import difflib
import os
import sys

from sync_from_braintrust import LIVE_PROMPTS, TEXT_DIR, fetch_live_text


def drift(slug: str, repo_text: str | None, live_text: str) -> str:
    """Return a unified diff of repo vs live, or "" when they match."""
    if repo_text is None:
        return f"{slug}: no repo copy"
    return "".join(
        difflib.unified_diff(
            repo_text.splitlines(keepends=True),
            live_text.splitlines(keepends=True),
            "repo",
            "live",
        )
    )


def main() -> int:
    if not os.environ.get("BRAINTRUST_API_KEY"):
        print("BRAINTRUST_API_KEY is required", file=sys.stderr)
        return 2
    drifted = 0
    for slug, stem in LIVE_PROMPTS.items():
        path = TEXT_DIR / f"{stem}.md"
        diff = drift(slug, path.read_text() if path.is_file() else None, fetch_live_text(slug))
        if diff:
            drifted += 1
            print(f"DRIFT {slug} ({stem}.md)\n{diff}")
    print(f"{drifted} drifted of {len(LIVE_PROMPTS)}")
    return 1 if drifted else 0


if __name__ == "__main__":
    sys.exit(main())
