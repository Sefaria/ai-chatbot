# Deep research on the person's own AI account: a staff trial

Status: built, off by default, not yet run with a real account. Builds on `2026-12-22-deep-research.md`.
How it works and how to switch it on: "wallet" in `docs/ARCHITECTURE.md`.

## What was decided (Yotam, 2026-12-28)

- **Any account the AI Wallet offers may be used**, plan logins included. The page cannot tell a Claude plan from a Claude API
  key. The wallet's Claude and ChatGPT plan logins reuse the logins of Claude Code and Codex, and Anthropic's published terms do
  not allow others to route requests through a person's plan. So the page names the account and says this before every start.
- **Built in full before the first real run.**
- **It runs in the preview of the deep research pull request**, with a second worker that takes wallet runs only.
- **Only the report and the counts are kept.** The stored turns are deleted when a run ends, and nothing goes to Braintrust.

## How

- The research stays in our worker. Each model turn is a row; the open page takes it, asks the wallet and posts the answer.
  Searches, limits, quote checks and the report are the same code as for a normal research.
- The page talks to `window.aiwallet` with a small client of our own, with no new package in the widget.
- The plan and the content filter still run on Sefaria's key.
- A tab that stays closed for five minutes ends the run with a partial report.

## To learn from the first real run

- Tokens, time, cost, and how much the wallet reuses of what it already sent. By estimate a run is 3.6 million tokens or more, and
  the wallet's default limit for a site is 2 million a day, so a tester raises it first.
- Whether the real extension behaves as its documents say. All tests use a pretend one.

## Before it could go to anyone but staff

- The terms question, for each provider.
- What a run does in a hidden tab, where the browser slows timers down.
- The Hebrew texts are a draft.
