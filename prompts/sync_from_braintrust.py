"""Pull the live prompts from Braintrust into prompts/prompt_text/.

Reads core, response-format, Translation, core-v2 (v2.6), guardrail-checker and router-classifier with BRAINTRUST_API_KEY and writes each to its
file. The repo copy is the fallback the server serves when Braintrust is unreachable.
Run it by hand: `BRAINTRUST_API_KEY=... python prompts/sync_from_braintrust.py`.
Core is written with its `{{response_format}}` placeholder intact.
"""

import json
import os
import pathlib
import sys

PROJECT = os.environ.get("BRAINTRUST_PROJECT", "On Site Agent")
TEXT_DIR = pathlib.Path(__file__).parent / "prompt_text"

# slug -> file stem in prompt_text/, from prompt_text/slugs.json (the server prompt service reads
# the same file for its repo fallback).
LIVE_PROMPTS = json.loads((TEXT_DIR / "slugs.json").read_text())
PLACEHOLDER_VARS = {"response_format": "{{response_format}}"}


def fetch_live_text(slug: str) -> str:
    """Return the system message of the live prompt `slug`."""
    import braintrust

    prompt = braintrust.load_prompt(project=PROJECT, slug=slug)
    built = prompt.build(**PLACEHOLDER_VARS)
    for message in built.get("messages", []):
        if message.get("role") == "system":
            content = message["content"]
            if isinstance(content, list):
                content = "".join(block.get("text", "") for block in content)
            return content
    raise RuntimeError(f"Prompt '{slug}' has no system message")


def main() -> int:
    if not os.environ.get("BRAINTRUST_API_KEY"):
        print("BRAINTRUST_API_KEY is required", file=sys.stderr)
        return 2
    for slug, stem in LIVE_PROMPTS.items():
        (TEXT_DIR / f"{stem}.md").write_text(fetch_live_text(slug))
        print(f"Wrote {stem}.md from {slug}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
