# Deep research

- repo: Sefaria/ai-chatbot
- branch: deep-research (pushed as feat/deep-research)
- base: b6ae99ce

kind: feature
- size: large

Status: built, in review. Off by default (`DEEP_RESEARCH_MODE=off`).

## In plain words

A learner, teacher or researcher asks a large question. The assistant may ask one clarifying question, shows a short plan, and after Start it researches Sefaria's library over many steps in a separate worker process. The person sees the real steps, can stop at any time, can close the page, and finds the report later in chat history. Every quote in the report is checked in code against the text that was opened.

## Goal criteria

- G1 With the flag off, ordinary chat and the widget are unchanged and no research code runs.
- G2 An allowed user can ask, answer at most one clarifying question, edit and start a plan, watch real steps, stop, leave and come back.
- G3 The report cites only passages opened in this run. A quote that is not word for word in its passage is removed, with the claim that rests on it; one that is almost word for word is replaced by the passage's own words.
- G4 Code holds the limits: time, tool calls, dollars, runs per user per day, dollars per day for the site, runs at once. They hold on stop, timeout and crash.
- G5 The research agent receives only the read-only research tools.
- G6 The interface follows the design system, works in Hebrew and English, at 320 px, by keyboard and with a screen reader.

## Decisions

- Research runs in a worker process started by `manage.py run_research_worker`, with a Postgres queue. Alternatives: inside the web request; a queue service. Consequences: long runs hold no web thread; production needs a separately approved worker deployment. Measure: runs that end without a report. Review: 2027-01-31
- Its own Django app, `research`. Alternatives: add to `chat`. Consequences: no migration number clash with open pull requests, small edits to shared files. Measure: shared files changed. Review: 2027-01-31
- The widget polls a short status request. Alternatives: server-sent events. Consequences: no thread held per viewer; updates come every two seconds. Measure: status request p95 time. Review: 2027-01-31
- The model hands in the report through a structured tool, and code renders it. Alternatives: free Markdown. Consequences: quotes, claims and sources can be checked one by one. Measure: quotes removed per report. Review: 2027-01-31
- The model loop and the search backend are two small interfaces. The first implementations are the Claude Agent SDK and the existing Sefaria tools; since step 7 the default backend is the PageIndex service. Alternatives: call them directly. Consequences: the planned move to an own loop, and PageIndex, can be added without touching the worker. Measure: files changed when the second backend is added. Review: 2027-01-31
- `staff` mode uses a list of Sefaria user ids in the server environment. Alternatives: trust the page. Consequences: an empty list means nobody. Measure: refused requests. Review: 2027-01-31
- Starting limits: 8 minutes, 40 tool calls and 2 dollars a run; 3 runs a user a day; 50 dollars a day for the site; 2 runs at once. Alternatives: no daily limits at first. Consequences: all are settings. Measure: share of runs that hit a limit. Review: 2027-01-31
- Research text is not sent to tracing, and logs hold ids, counts, times, cost and the stop reason. Alternatives: trace as chat does. Consequences: debugging uses the run's own event table. Measure: a test that captures the logs. Review: 2027-01-31

## Changes

- Step 1: the exact run object per status is in `server/research/tests/fixtures/contract/`; the widget is built against these.
- Step 1: `short_answer` is a list of items, like a finding's; `not_found` is a list of strings; `stats` is `{sources, minutes}`.
- Step 1: `stopReason` is `user`, `time_limit`, `tool_limit`, `cost_limit` or `error`; `report.partial_reason` is `stopped`, `limit` or `failed`.
- Step 1: a malformed body answers 400 `Invalid request` and a bad token 401 `userId_expired` or `invalid_userId`, as chat does. A user who is not allowed gets 404 from `capability` too.
- Step 1: runs waiting for the person hold no slot; limits are checked at create, answer and start. The site's dollar limit answers `busy`. A day is a UTC day.
- Step 1: Stop before the research starts gives `cancelled`; repeating Stop returns the run unchanged.
- Step 1: two more settings, `DEEP_RESEARCH_MIN_MINUTES` (3; since replaced by `DEEP_RESEARCH_USUAL_MINUTES`) and `DEEP_RESEARCH_WORKER_STALE_SECONDS` (60).

- Step 2: the search backend finds by keyword; semantic search is not used, as it needs a key and its answer has no settled shape.
- Step 2: the ledger also keeps each passage's segments with their refs, so a cited segment or range is checked on its own. A segment's Hebrew ref is its section's name with its own number; a segment of a passage over several sections has none.
- Step 2: a passage longer than 20,000 characters over both versions is cut between segments; the model is told, and only what it saw is kept.
- Step 2: quotation marks inside a claim, around four words or more, are checked like a quote. A disagreement left with one position is removed.
- Step 2: a translation is credited to a published version only when it is word for word in it, otherwise to the assistant. Each `not_found` entry is prefixed to say it concerns these searches.
- Step 3: the guardrail runs in the web request (create, answer, edited plan), not in the worker. 422 `not_allowed_question` also carries `message`, the guardrail's public wording.
- Step 3: the loop interface is `run(system, prompt, tools, limits, should_stop, on_usage)`. The SDK loop counts usage from stream events, per message, and estimates the output of a message it cut off.
- Step 3: the CLI shows the model only 2 KB of a long tool result unless each tool raises that limit; the research tools do.
- Step 3: the planner hands in through a `submit_plan` tool, so planning uses the same loop, budget and scripted mode as research.
- Step 3: notes are kept on the run. The saved report has `message_kind` `research_report`, with no change to the chat models. The rolling summary is written by code from the report, without a model call.
- Step 3: a run cut by a limit is `partial` even with nothing noted; one that fails with nothing read is `failed`, with a short message in history. A report handed in before a limit was hit stays `done`.
- Step 3: stopped, lost and crashed runs: a lease that ran out is taken up once; a third claim ends the run without a model call. SIGTERM does not count as a crash.
- Step 3: new settings `DEEP_RESEARCH_MODEL`, `RESEARCH_LOOP`, `RESEARCH_SCRIPT`, `DEEP_RESEARCH_REPORT_RESERVE_SECONDS` (150; 90 was less than the 93 s a real run took to write its report), `_RESERVE_USD` (2), `_PLAN_SECONDS` (60), `_PLAN_TTL_HOURS` (24), `_LEASE_SECONDS` (30), `_POLL_SECONDS` (0.5).
- Step 4: research state is in `src/lib/researchSession.svelte.js`, with small `ResearchChip` and `ResearchIcon` components beside the three planned ones.
- Step 4: step 5 must send `researchRunId` on the question and report messages of a conversation, and `researchStatus` (the run's status) on each history list row; the widget already reads both.
- Step 4: the report has no thumbs up or down: feedback needs a trace id, and research is not traced.
- Step 4: a status poll is every 2 s, and every 10 s while hidden or waiting for the person.
- Step 4: copy added beyond the design spec (`planning.title`, `refused.question`, failed step names, more announcements).
- Step 4: with research on, the text box, the chip (inline start) and Send or Stop (inline end) share one bordered box, and the help line is under it. With research off the footer is unchanged.
- Step 5: history adds `researchRunId` to a run's question and saved answer, and `researchStatus` to list rows, from `research/history.py`; not at all when the flag is off, and `chat/serializers.py` is unchanged.
- Step 5: deleting a conversation empties its runs and deletes their events and passages; the empty row stays so the daily limits still count it, and the run endpoints answer `not_found`. It does so with the flag off too.
- Step 5: `purge_research` deletes whole runs older than `RESEARCH_RETENTION_DAYS` (run, events, passages); the report is then only its saved message, which the widget shows when the run is gone.
- Step 5: the live browser test is `e2e/research-live-server.spec.js` with `research/tests/live_server.py`; CI's widget job now has Python and Postgres for it.
- Step 5: a refused answer or edited plan now counts its guardrail cost against the run; a failed search step is named `search`; browsing the top of the library records no step.
- Step 6: limits and duplicates are checked before the guardrail call too. A check paid for and then refused by a limit is kept on an empty `failed` run that counts toward the day's dollars only.
- Step 6: a `messageId` already taken outside the person's own rows is stored under a fresh id and answered like a new one.
- Step 6: the run keeps no `owner_ids`; the app has one initial migration.
- After the live runs: a quote item that is almost word for word in the passage it cites shows that passage's own words instead of being removed (`near` in `quotes.py`, with its limits as constants). An added or dropped word, a changed negation, a wholly different word, or two places that fit about equally well still remove it. Quoted words inside a claim keep the exact rule. The log holds only the number replaced.
- Step 7: deep research searches the library through the sefaria-pageindex service by default (`DEEP_RESEARCH_BACKEND=pageindex`, `PAGEINDEX_MCP_URL`, `PAGEINDEX_TOKEN`); the Sefaria API backend stays as `sefaria`. Neither stands in for the other: without the service research is unavailable.
- Step 7: the interface did not grow. "Which part of the library" is inside `browse`: a few words that name no category, book or ref go to the service's `route`; `find` with a `book` that names no book is searched as a category.
- Step 7: the service gives no version titles, so none are stored or shown.
- Step 7: the MCP client is the one of `fastmcp`, already a dependency. Its loggers are silenced, as they print each request and answer.
- Step 7: the worker asks the service every 15 s, between runs, whether it is there.
- Preview: in the Coolify preview of #398 research is on for everyone signed in, and the worker runs beside gunicorn (`PREVIEW_PR` in `server/scripts/serve.sh`); production keeps a separate process.
- Redesign (2026-12-23, chosen by Yotam from four directions): one card in the chat carries a run from plan to report, and what it reads collects in it under Sefaria's categories, each with its design-system colour. The report opens over the chat, with a row of sections and a way back. This replaces step 4's inline report, step list and help line.
- Limits (2026-12-23, Yotam): 30 minutes, 150 tool calls and $10 a run, 10 runs a person a day, after two test runs ended on a limit; $50 a day for the site stays. Before: 8 minutes, 40, $2 and 3.
- Depth (2026-12-23, asked for: deep research, nothing forced): a plan is steps with questions under them and says what the report will contain; long reads, links by work, a review before the report; effort high; limits are a safety net of 90 minutes, 600 tool calls and $12 a run, $90 a day for the site to begin with. Before: 30 minutes, 150, $10 and $50. A passage is now cut at 52,000 characters, the report reserve is 900 s and $3, planning may take 150 s. No paid run has measured any of it.
- Redesign: the planner also names the research (`ResearchRun.title`), and each source keeps its primary category (`ResearchSource.category`), looked up beside the read. Without one a source is listed under "Other sources".
- Report, after Yotam read real ones (2026-12-23): a source is a number in the text that opens it beside the chat, with no boxes or colour marks between the lines; the label on the assistant's own synthesis is gone, and one line at the end says whose wording it is; what was not found and the list of sources open on request; the row of sections is one wide control.
- Search (2026-12-23, asked for by Yotam): `find` asks PageIndex and Sefaria's semantic search together; topic pages and dictionaries are tools of their own. Each person chooses which are used, on the plan; the Settings tab can use the same endpoint once it is out.
- Redesign: the Hebrew strings are in `he.json` as a draft, to be settled in Weblate.

## Insights

- none yet

## Assumptions

- proven: explicit SDK options decide which tools and settings the research model gets, and a test asserts them (server/research/loop/claude_sdk.py).
- proven: a stopped SDK run returns no cost, so usage must be summed per message (server/chat/V2/agent/sdk_runner.py:86).
- proven: the agent sees no earlier messages except the rolling summary, so a follow-up needs the report in the summary (server/chat/V2/views.py:597).
- proven: tests need Postgres (server/chatbot_server/test_settings_postgres.py:1).
- inferred: the default model follows the report tool's schema reliably; step 3 settles it with the repair path, and the evals will measure it.

## Out of scope

- Evals and paid runs, parallel readers, web search, exports, production deployment, publishing prompts, changes to ordinary chat.

## Review focus

- Limits on every path; ownership checks on every endpoint; tool list; quotes and claims; late results after Stop; Hebrew layout; nothing private in this public repository.

## Validation

- A full run through the real worker and API with a scripted model, in the browser, in both languages; plus one real model run by a developer before the flag is turned on anywhere.

## Contract

Statuses: `planning`, `needs_answer`, `plan_ready`, `queued`, `running`, `stopping`, then one of `done`, `partial`, `stopped`, `failed`, `cancelled`, `expired`.

All requests are POST with the user token in the body, as elsewhere in the API. Every response about a run is the same run object.

| Path under `/api/v2/research/` | Body | Answer |
|---|---|---|
| `capability` | identity | `{enabled, available, runs_left, runs_total, minutes: [usual least, usual most], sources, models?, model?}` (the last two only where there is a choice of model) |
| `preferences` | identity, `sources` or `model` (optional) | `{sources, models?, model?}` |
| `runs` | identity, `sessionId`, `messageId`, `text`, `locale` | 201 run |
| `runs/<id>` | identity, `after` (last event seq) | run with new events |
| `runs/<id>/answer` | identity, `text` or `skip` | run |
| `runs/<id>/start` | identity, `plan` (optional edited steps), `plan_report` (optional) | run |
| `runs/<id>/stop` | identity | run |
| `active` | identity, `sessionId` | `{run or null}` |

Run object: `{id, sessionId, messageId, status, question, clarification, plan[], planReport, minutes, sourcesRead, startedAt, elapsedSeconds, limitSeconds, stopReason, events[{seq, type, args}], report, reportMessageId, runsLeft, model?, modelFallbackFrom?}` (the last two only where there is a choice of model, or after a fallback).

Event types: `search {query}`, `read {ref, he}`, `links {ref, he}`, `browse {title, he}`, `check {}`, `write {}`, `failed {type}`. The widget words them.

Errors: `{error}` with `research_unavailable` (404 when not allowed, so nothing is revealed), `daily_limit` (429), `busy` (429), `not_allowed_question` (422), `wrong_state` (409), `not_found` (404).

Report: `{lang, title, short_answer[], findings[{heading, items[]}], disagreements[{topic, positions[{holder, text, refs[]}]}], not_found[], sources[{ref, he, url, version, language}], partial, partial_reason, stats}`. An item is one of `{kind: claim, text, refs[]}`, `{kind: quote, text, ref, translation, translated_by}`, `{kind: synthesis, text, refs[]}`.

## Step 1: The app, its data, limits and API [G1] [G2] [G4]
executor: subagent claude-sonnet-5-5
files: server/research/__init__.py (new), server/research/apps.py (new), server/research/models.py (new), server/research/states.py (new), server/research/access.py (new), server/research/limits.py (new), server/research/serializers.py (new), server/research/views.py (new), server/research/urls.py (new), server/research/migrations/0001_initial.py (new), server/research/tests/ (new), server/chatbot_server/settings.py, server/chatbot_server/urls.py, server/pyproject.toml, server/.env.example
Produces: the contract above; run, event, source and worker-heartbeat tables; legal state changes in one place under a row lock; limits counted in Postgres under a lock; ownership on every endpoint; capability false when no worker has a recent heartbeat.
- check: cd server && pytest --ds=chatbot_server.test_settings_postgres -q -m "not xfail"
- check: cd server && ruff check . && ruff format --check .

## Step 2: Search backend, source ledger and report checks [G3]
executor: subagent claude-sonnet-5-5
after: 1
files: server/research/backends/__init__.py (new), server/research/backends/base.py (new), server/research/backends/sefaria.py (new), server/research/ledger.py (new), server/research/quotes.py (new), server/research/report.py (new), server/research/tests/
Produces: find, browse, read, links and resolve; full text with version and language in the ledger; footnotes stripped before comparing; quotes, refs and links checked; a claim falls with its quote; Markdown for chat history; a partial report built from checked findings without a model call.
- check: cd server && pytest --ds=chatbot_server.test_settings_postgres -q -m "not xfail" research
- check: cd server && ruff check . && ruff format --check .

## Step 3: The agent and the worker [G2] [G4] [G5]
executor: subagent claude-sonnet-5-5
after: 2
files: server/research/loop/ (new), server/research/prompts/ (new), server/research/planner.py (new), server/research/agent.py (new), server/research/budget.py (new), server/research/worker.py (new), server/research/management/commands/run_research_worker.py (new), server/research/tests/
Produces: planning with at most one question; the guardrail on question, answer and edited plan; one agent with only the research tools; budget summed per message with a reserve for the report; one repair (`correct_report`: only the items that failed, by id); lease, heartbeat and one resume after a crash; Stop beats a late result; a scripted loop for tests and local use.
- check: cd server && pytest --ds=chatbot_server.test_settings_postgres -q -m "not xfail"
- check: cd server && ruff check . && ruff format --check .

## Step 4: The widget [G1] [G2] [G6]
executor: subagent claude-sonnet-5-5
after: 1
files: src/lib/research.js (new), src/components/ResearchRun.svelte (new), src/components/ResearchPlan.svelte (new), src/components/ResearchReport.svelte (new), src/components/ProgressTrail.svelte, src/components/Accordion.svelte, src/components/LCChatbot.svelte, src/i18n/locales/en.json, e2e/research.spec.js (new), tests/research.test.js (new)
Produces: every state of the design spec, wired to the contract through a mocked API.
- check: npm run build
- check: node --test tests/*.test.js
- check: npx playwright test --project=chrome research

## Step 5: Join, history, deletion, local run and docs [G1] [G2] [G3]
executor: subagent claude-sonnet-5-5
after: 3, 4
files: server/research/worker.py, server/chat/serializers.py, server/chat/views.py, src/components/LCChatbot.svelte, start.sh, docker-compose.local.yml, docs/ARCHITECTURE.md, docs/TESTING.md, server/CLAUDE.md, src/CLAUDE.md, e2e/research-live-server.spec.js (new)
Produces: reports and running research in history; follow-up questions know the report; deleting a conversation deletes its research; a purge command with a retention setting; the worker in local start scripts; docs; a browser test against the real server and worker with the scripted model.
- check: cd server && pytest --ds=chatbot_server.test_settings_postgres -q -m "not xfail"
- check: npm run build
- check: npx playwright test --project=chrome

## Step 6: Verify and review [G1] [G2] [G3] [G4] [G5] [G6]
executor: lead
after: 5
files: none
Produces: the checks again, the browser run in both languages, one whole-diff review, fixes, the pull request.
- check: cd server && pytest --ds=chatbot_server.test_settings_postgres -q -m "not xfail"
- check: npm run build

## Publish

- Push the branch `feat/deep-research` and open a draft pull request. No merge, no deployment, no prompt publishing.
