"""Response format prompt, injected into the core agent's system prompt.

Run directly to push this prompt to Braintrust. With no env vars set the push
is blocked by a safety gate: set PROMPT_SLUG_OVERRIDE to push to a sandbox slug
instead. `--profile <name>` (default ANSWER_MODEL_PROFILE, else sonnet-4-6) pushes
that model profile's prompt file to that profile's slug. See prompts/plan.md for
the full local-testing workflow and docs/MODEL_UPGRADE.md for model upgrades.
"""

import sys

from utilities import push_profile_prompt

if __name__ == "__main__":
    sys.exit(push_profile_prompt("response_format"))
