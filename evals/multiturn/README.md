# Multi-turn evals for the Library Assistant

31 conversations (117 user turns) in `cases.jsonl`, scored turn by turn.

| category | conversations | turns |
|---|---|---|
| followup (references to the previous answer) | 12 | 26 |
| directive (standing instruction, checked on turns 3-6) | 8 | 40 |
| topic_switch | 5 | 15 |
| long (11 turns) | 3 | 33 |
| control (single turn) | 3 | 3 |

## Case format

One JSON object per line: `id`, `category`, `turns[]`. Each turn has `user` plus optional expectations:
`must_mention` (any-of), `must_mention_all`, `must_cite` (ref prefixes, any-of), `max_paragraphs`, `max_words`,
`language` (`he`/`en`), `must_not` and `must_match` (regexes), `goal` (plain-language expectation for the judge).
See `scorers.py`.

## Scoring

Per turn: code score (fraction of checks passed), judge score (one `claude-haiku-5-5` call given the earlier turns,
the answer and the goal; 0-1), quality = mean of the two. Per conversation: mean code, judge, quality, follow-up
quality (turn 2+), last-turn quality, all-code-pass. Spend ledger records answer and judge cost.

## Run

Start a server yourself (the runner never starts or stops one). From `server/` of the checkout under test:

```bash
set -a; . ~/.config/la-p13n/ab-keys.env; set +a
export DB_NAME=ai_chatbot_eval DB_USER=postgres DB_PASSWORD=postgres DB_HOST=localhost DB_PORT=55432   # never the pytest DB
# Isolate the Claude CLI the server spawns, like a production container (no host CLAUDE.md files, MCP servers, plugins):
mkdir -p ~/runs/cli-config-empty
export CLAUDE_CONFIG_DIR=~/runs/cli-config-empty CLAUDE_CODE_DISABLE_CLAUDE_MDS=1
python manage.py migrate
python manage.py runserver 127.0.0.1:8771 --noreload      # add ANSWER_MODEL_PROFILE=..., ANSWER_EFFORT=..., HISTORY_MODE=... per arm
```

Then, from `evals/`:

```bash
set -a; . ~/.config/la-p13n/ab-keys.env; set +a
python -m multiturn.run_multiturn --arm sonnet46-summary --base-url http://127.0.0.1:8771 \
  --server-isolated --report-md <path>/eval-baseline.md [--limit N] [--ids a,b] [--cases file.jsonl] [--no-braintrust]
```

`--arm` is only a label (experiment `la-mt-<arm>-<date>`, ledger rows); the model is whatever the server runs.
Each conversation gets a fresh session and a fresh user token, and conversations run one at a time.
Results JSON goes to `~/runs/<experiment>.json`. Braintrust project "On Site Agent", dataset `la-multiturn-v1`.

Tokens and cost come from the SSE `message` event `stats` (inputTokens includes cache; cost includes guardrail,
router and summary calls). TTFT is the first `partial` event with text.

## Why the server must be isolated

Measured on this host with a logging proxy (one single-turn control, Sonnet 4.6): without isolation the CLI loads
`~/.claude` plugins/MCP servers (56 user-level `mcp__` tools earlier, 3 here) and every `CLAUDE.md` up the tree, giving
about 156k input tokens and $0.155 per turn. With `CLAUDE_CONFIG_DIR` pointing at an empty dir and
`CLAUDE_CODE_DISABLE_CLAUDE_MDS=1` it is about 64k tokens and $0.057. What remains is what a production container sends:
the CLI's built-in tools and bundled skills, the repo's MCP tools and the prompt. (`CLAUDE_CODE_DISABLE_CLAUDE_MDS`
also drops `server/CLAUDE.md`, about 6k chars, which a container would load from `/app`; accepted.) The runner cannot
see the server's environment, so it requires `--server-isolated` as your confirmation.

## Spend ledger

`--ledger <path>` or the `LA_MULTITURN_LEDGER` env var (required; there is no default path). Before every answer call
($0.12 x 1.5) and every judge call ($0.004 x 1.5) the runner refuses to go on if total spent (including the conversation in
flight) + estimate > $50 (`--cap`); after every answer and judge call it writes the spend to the file atomically (a crash
keeps it counted). A `--cap` above 50 is refused unless `LA_MULTITURN_ALLOW_CAP_ABOVE_50=1` is set. The `must_fail`
control case is reported separately and flagged loudly (exit code 2) if it passes. A run that stops early (spend cap or pilot projection) exits 3. The judge price is a padded estimate ($1.5/$7.5 per M tokens).
`--pilot-extrapolate N --pilot-limit USD` stops after N conversations if the projected full-run cost is too high.

Tests: `cd evals && pytest multiturn -q` (no network).
