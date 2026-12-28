# Architecture

## Overview

LC Chatbot is an embeddable AI assistant for Jewish text learning. The V2 backend uses a layered runtime:

1. API entrypoints in `server/chat/V2/views.py` (SSE) and `server/chat/V2/anthropic_views.py` (Anthropic-compatible JSON).
2. Agent facade in `server/chat/V2/agent/claude_service.py`.
3. Turn orchestration in `server/chat/V2/agent/turn_orchestrator.py`.
4. Specialized agent modules for guardrails, prompt assembly, SDK execution, tool runtime, tracing, and metrics.
5. Persistence/summaries handled outside agent internals (`services/`, `logging/`, `summarization/`).

Core data path:

```text
Svelte Web Component -> Django REST API -> Claude Agent SDK (+ MCP tools) -> Sefaria APIs
```

## Runtime Layers

| Layer | Primary Files | Responsibility |
|---|---|---|
| API Layer | `server/chat/V2/views.py`, `server/chat/V2/anthropic_views.py` | Validate/authenticate request, create/load session, persist user message, call agent, persist final result, return SSE/JSON response |
| Agent Facade | `server/chat/V2/agent/claude_service.py` | Public entrypoint (`send_message`), dependency wiring, Braintrust runtime setup, compatibility exports |
| Turn Orchestration | `server/chat/V2/agent/turn_orchestrator.py` | End-to-end turn control flow: guardrail -> prompt -> tools -> SDK -> metrics/logging |
| Specialized Agent Modules | `server/chat/V2/agent/*.py` | Single-concern modules for prompt/tool/sdk/tracing/metrics/progress/helpers |
| Persistence + Summary | `server/chat/V2/services/`, `server/chat/V2/logging/`, `server/chat/V2/summarization/` | Session/message writes, response logging, rolling conversation summary updates |

## System Flow

### Streaming Endpoint (`POST /api/v2/chat/stream`)

https://mermaid.ai/d/9af27e86-3194-4e3c-8d7f-d62d9b0d6c07

```mermaid
sequenceDiagram
    autonumber
    participant FE as Frontend Client
    participant V as views.py\nchat_stream_v2
    participant DB as services/logging/summarization
    participant F as claude_service.py\nClaudeAgentService
    participant O as turn_orchestrator.py
    participant M as agent modules\n(guardrail/prompt/tool/sdk/trace/metrics)

    FE->>V: POST /api/v2/chat/stream
    V->>DB: authenticate + create/get session + load summary + save user message
    V->>F: send_message(messages, context, on_progress)
    F->>O: run_turn(...)
    O->>M: guardrail, prompt build, tool runtime, SDK run
    M-->>O: final text + tool calls + usage + trace metadata
    O-->>F: AgentResponse
    F-->>V: AgentResponse
    V->>DB: update summary + persist assistant + update session aggregates
    V-->>FE: SSE progress events + final message event
```


### Anthropic-Compatible Endpoint (`POST /api/v2/chat/anthropic`)

```mermaid
sequenceDiagram
    autonumber
    participant BT as Braintrust/Eval Client
    participant A as anthropic_views.py\nchat_anthropic_v2
    participant DB as services/logging
    participant F as ClaudeAgentService
    participant O as TurnOrchestrator

    BT->>A: POST /api/v2/chat/anthropic
    A->>DB: authenticate + session handling + save user message
    A->>F: send_message(messages, context)
    F->>O: run_turn(...)
    O-->>F: AgentResponse
    F-->>A: AgentResponse
    A->>DB: persist assistant + session stats
    A-->>BT: Anthropic Messages API-style JSON
```


With deep research on, a turn in a conversation that has a research report also carries the owner's
latest one (`research/history.py`, capped), as a data section of the agent's system prompt after the
core prompt; the guardrail does not see it.

## Agent Architecture (`server/chat/V2/agent/`)

### Why the split exists

The agent was split to improve:

1. Clarity: each file has one primary responsibility.
2. Testability: orchestration and helpers can be validated independently.
3. Compatibility: public facade/imports remain stable for callers and tests.

### Module Responsibility Map

| Module | Responsibility | Used By |
|---|---|---|
| `claude_service.py` | Public facade, dependency wiring, Braintrust runtime setup, compatibility exports | `views.py`, `anthropic_views.py`, tests |
| `turn_orchestrator.py` | Coordinates full turn lifecycle | `claude_service.py` |
| `contracts.py` | Shared dataclasses/types (`AgentResponse`, `AgentProgressUpdate`, `ConversationMessage`, `MessageContext`) | views, logging, orchestrator, exports |
| `guardrail_gate.py` | Executes guardrail and maps blocked results to `AgentResponse` | orchestrator |
| `prompt_pipeline.py` | Conversation serialization + prompt assembly | orchestrator |
| `tool_runtime.py` | Builds SDK tool handlers, emits tool progress, records tool call previews | orchestrator |
| `sdk_options_builder.py` | SDK option feature-detection and option construction | orchestrator |
| `sdk_runner.py` | SDK query/receive loop and text extraction from SDK message shapes | orchestrator |
| `trace_logger.py` | Braintrust span payload logging (input/prompt/error/success) | orchestrator |
| `metrics_mapper.py` | Token/cost normalization and final `AgentResponse` construction | orchestrator |
| `tracing_runtime.py` | Process/thread Braintrust tracing setup helper | facade |
| `progress.py` | Safe callback emission wrapper | orchestrator |
| `helpers.py` | Pure helpers (`extract_refs`, `truncate`) | trace/tool/facade |
| `tool_executor.py` | Routes tool calls to `SefariaClient`, normalizes tool results | tool runtime |
| `tool_schemas.py` | JSON schemas for all exposed tools | orchestrator/tool runtime |
| `sefaria_client.py` | Async HTTP client for Sefaria APIs and semantic search service | tool executor |

## Public Interfaces and Contracts

Stable public surface used outside internal modules:

1. `get_agent_service()` from `server/chat/V2/agent/claude_service.py`.
2. `ClaudeAgentService.send_message(...) -> AgentResponse`.
3. Dataclasses exported from `server/chat/V2/agent/contracts.py` via `server/chat/V2/agent/__init__.py`:
   - `AgentResponse`
   - `AgentProgressUpdate`
   - `ConversationMessage`
   - `MessageContext`

Compatibility notes:

1. `extract_refs` remains exported from `claude_service.py` for existing tests/imports.
2. `_BRAINTRUST_SETUP_DONE` remains module-level in `claude_service.py` to preserve tracing setup semantics and test compatibility.

## Tools

Tool call stack:

```text
tool_runtime.py -> tool_executor.py -> sefaria_client.py -> Sefaria HTTP APIs
```

Tools are declared in `tool_schemas.py`. Each schema carries a `surfaces` marker
naming where it is exposed — `"agent"` (the Library Assistant) and/or `"mcp"` (the
public MCP server in `mcp_server/`). A schema without the marker is agent-only, so
forgetting it keeps a tool off the public server rather than leaking it onto it.

Agent tools (18, plus 3 Labs-gated):

1. `get_text`
2. `specific_keyword_search`
3. `get_current_calendar`
4. `semantic_search`
5. `get_links_between_texts`
6. `search_in_book`
7. `search_in_dictionaries`
8. `get_english_translations`
9. `validate_refs`
10. `get_topic_details`
11. `clarify_name_argument`
12. `clarify_search_path_filter`
13. `catalog_get_node`
14. `catalog_get_children`
15. `catalog_search`
16. `catalog_query`
17. `get_available_manuscripts`
18. `get_manuscript_image`

Labs-gated (`LABS_TOOL_NAMES`, require a user token): `search_user_source_sheets`,
`get_source_sheet`, `create_source_sheet`.

MCP-only: `validate_response_links`, which checks a client's draft response for
unsafe or unresolvable links. The public MCP server (`chat.sefaria.org/mcp`) serves
every agent tool except the Labs-gated ones, plus this one; `test_mcp_server.py`
pins the exact list.

Tool runtime behavior:

1. Emits `tool_start` and `tool_end` progress updates.
2. Records structured tool call metadata (`tool_name`, `tool_input`, preview output, error flag, latency).
3. Returns normalized content blocks back to the SDK loop.

## Observability

Braintrust tracing behavior:

1. Turn is wrapped in `chat-agent` traced span.
2. Guardrail check is logged under child span `guardrail`.
3. `trace_logger.py` logs:
   - input context (message, page URL, summary, model, session)
   - prompt metadata (prompt id/version, summary inclusion, system prompt placement)
   - errors (status/error + latency)
   - success output (content, refs, tool calls + metrics)
4. `metrics_mapper.py` normalizes usage into standard metric keys (`prompt_tokens`, `completion_tokens`, cache metrics, total tokens, cost).
5. `views.py` and `anthropic_views.py` flush Braintrust buffers at request completion.

## Data and Persistence

Persistence is intentionally outside agent internals.

### Models

1. `ChatSession` stores aggregate/session state (`turn_count`, `message_count`, rolling summary text, token/tool/cost totals).
2. `ConversationSummary` stores structured rolling summary used for prompt context.
3. `ChatMessage` stores user/assistant messages, linkage (`response_message`), latency/status, and assistant metadata (model/tool/token/cost fields).
4. `RouteDecision` is legacy/analytics and not part of primary V2 agent flow.

### Write ownership

1. Session creation/lookup: `server/chat/V2/services/session_service.py`.
2. User message persistence: `server/chat/V2/services/chat_service.py`.
3. Assistant/error persistence + session aggregate updates: `server/chat/V2/logging/turn_logging_service.py`.
4. Rolling summary updates: `server/chat/V2/summarization/summary_service.py`.

## API Endpoints

Defined in `server/chat/urls.py`.

| Endpoint | Method | Description |
|---|---|---|
| `/api/v2/chat/stream` | POST | Primary SSE chat endpoint |
| `/api/chat/stream` | POST | Alias to V2 streaming endpoint |
| `/api/v2/chat/anthropic` | POST | Anthropic Messages API-compatible endpoint for eval/playground |
| `/api/v2/chat/feedback` | POST | Attach feedback metadata to Braintrust trace |
| `/api/v2/prompts/defaults` | GET | Return default prompt slug configuration |
| `/api/history` | GET | Conversation history; `userId` must be the encrypted user token (403 if invalid, 503 if `CHATBOT_USER_TOKEN_SECRET` is unset) |
| `/api/history/conversations` (and `/<session_id>`) | GET, PATCH, DELETE | Saved conversations; same token requirement as `/api/history` |
| `/api/admin/reload-prompts` | POST | Prompt cache invalidation; requires header `X-Admin-Token` equal to `ADMIN_API_TOKEN` (403 when missing, wrong or the env var is unset) |
| `/api/health` | GET | Health endpoint |
| `/api/v2/research/...` | POST | Deep research (see below); 404 when off or not allowed |

### Streaming final SSE message payload (shape)

```json
{
  "messageId": "msg_...",
  "sessionId": "sess_...",
  "timestamp": "2026-01-05T08:12:36.000Z",
  "markdown": "According to Jewish law...",
  "traceId": "...",
  "toolCalls": [],
  "session": {
    "turnCount": 3
  },
  "stats": {
    "llmCalls": 1,
    "toolCalls": 0,
    "latencyMs": 1200,
    "inputTokens": 400,
    "outputTokens": 200
  }
}
```

### Anthropic-compatible response (shape)

```json
{
  "id": "msg_...",
  "type": "message",
  "role": "assistant",
  "content": [
    { "type": "text", "text": "..." }
  ],
  "model": "claude-sonnet-4-5-20250929",
  "stop_reason": "end_turn",
  "stop_sequence": null,
  "usage": {
    "input_tokens": 400,
    "output_tokens": 200,
    "cache_read_input_tokens": 0,
    "cache_creation_input_tokens": 0
  },
  "metadata": {
    "trace_id": "...",
    "origin": "braintrust",
    "stats": {}
  }
}
```

## Dictation (`src/lib/dictation.js`, `DictationButton.svelte`)

A microphone beside Send writes speech into the text box, in ordinary chat and deep research
alike; it never sends. It uses the browser's own speech recognition, so it shows only where the
browser has it, and the sound may go to the browser's maker (a one-time line says so). Nothing is
recorded, sent to our server or logged by the widget.

While it listens, a small wave of bars shows the voice (`VoiceWave.svelte`). Desktop Chrome and
Edge measure its loudness with a second stream of their own (`src/lib/voiceLevel.js`), closed
with the listening. Phones, tablets and Safari do not open one, since it can silence
recognition there: their wave moves with the recognizer's own events. It listens in the interface language.
It shows only to someone the server offers deep research to (the state that shows the Deep
research chip), and then in ordinary chat too. A host can set the attribute `dictation="true"`
to show it without research, or `dictation="false"` to hide it. A change of user closes the
microphone.

## Deep Research (`server/research/`)

A large question, researched over many steps, with a report whose quotes are checked in code.
Off by default: `DEEP_RESEARCH_MODE=off|staff|all`, decided on the server from the verified token.
When a signed-in user opens the panel, the widget sends one capability request, also when the flag is off.

```text
widget -> /api/v2/research/ (POST, records what the person asked for)
       <- polls the run every 2 s
Postgres run table -> worker (manage.py run_research_worker) -> model + read-only library tools
                   -> report checked against the passages opened -> ChatMessage in history
```

- A run goes `planning` -> `needs_answer`? -> `plan_ready` -> `queued` -> `running` and ends
  `done`, `partial`, `stopped`, `failed`, `cancelled` or `expired`. `states.py` makes every move.
- One deep research to a chat: `runs` answers 409 `already_researched` in a conversation that has a
  run with status `done`. A run that ended any other way may be researched again.
- Endpoints: `capability`, `preferences`, `runs`, `runs/<id>`, `runs/<id>/answer|start|stop`,
  `runs/<id>/turn|turn/alive|turn/answer` (below), `active`. The exact
  run object per status is in `server/research/tests/fixtures/contract/`.
- A quote item must be word for word in the passage it cites. One that is almost so (a prefix
  letter, plene spelling, an abbreviation written out) is replaced by the passage's own words. An
  added or dropped word, another word, a changed negation, or two places that fit about equally
  well remove it, as does anything further off. Quoted words inside a claim must be exact.
- A report with problems gets one repair: the model sends only the corrected items, by id, with
  `correct_report`, and the whole report is checked again. If time or money runs out meanwhile,
  the first report stands without what failed. Research stops early enough to leave
  `DEEP_RESEARCH_REPORT_RESERVE_SECONDS` (900) and money for this. A report of the wrong shape
  may be sent three times.
- The money kept is the larger of `DEEP_RESEARCH_REPORT_RESERVE_USD` (3) and what the newest
  message's context (input, cache read and cache write) costs at its model's cache-write price,
  plus $1.5 (`REPORT_USD`, `budget.py`) for the report and one correction: after the prompt cache
  expired, writing the report costs the whole conversation again. At 850K tokens that is $5.75 on
  Opus 5.6 and $3.63 on Sonnet 5.6. A shortened conversation or another model lowers it with its
  next message. Before the first message, and without a price, the setting alone counts. It is
  never more than half the run's limit, so that a run with a small limit still does research.
- The limits are a safety net a normal run should not reach: 5400 s, 600 tool calls and $12 a
  run, $90 a day for the site, 2 runs at once. The time shown with a plan and behind the progress
  bar is the usual one, `DEEP_RESEARCH_USUAL_MINUTES` (10,40), capped by the limit. The model is
  told none of these numbers.
- The CLI would shorten a 1M model's conversation near 400K tokens, to save money. A research
  sets `CLAUDE_CODE_AUTO_COMPACT_WINDOW` to 900000 (`loop/claude_sdk.py`), so that it is shortened
  only near 867K, where one turn of 128K still fits. The CLI caps the value at a smaller model's
  window.
- A plan is 3 to 7 steps (8 after editing), each one string: a title, then a "- " line for each
  question under it. `plan_report` (`planReport`) says what the report will contain. The planner
  may first take 4 quick looks into the library, which write no step and take no tool call.
- Before its report the model calls `review` (no tool call is counted): the answer says what was
  opened for each line of the plan, what was opened and is in no note, and which works the
  searches found and nothing was opened from. The first report sent without one is sent back once;
  what holds of it is kept as a draft, not handed in. A Stop gives the person the draft. A shutdown
  gives a run with only a draft back, to be resumed; any other end of it (a limit, an error, a
  refusal, no second report) is `partial` with that reason and shows the draft. A turn that ends
  without a report is answered with "go on", at most twice.
- The person's words and the run's notes reach the planner and the research between tags
  (`tags.py`); a closing tag inside them is defused. What is stored and shown is not changed.
- The planner thinks at `medium`; research at `DEEP_RESEARCH_EFFORT` (`high`). A turn may write
  128,000 tokens.
- The worker holds a lease with a heartbeat. After a crash a run is resumed once. Time, tool
  calls, dollars, daily runs and runs at once are limited in code.
- The library is behind a small interface (`backends/base.py`: find, browse, read, links,
  resolve), chosen by `DEEP_RESEARCH_BACKEND`. The worker refuses an unknown value at startup and
  never uses one backend in the other's place.
  - `pageindex` (default): the [sefaria-pageindex](https://github.com/Sefaria/sefaria-pageindex)
    service, an MCP server over streamable HTTP at `PAGEINDEX_MCP_URL`, with `PAGEINDEX_TOKEN` in
    the Authorization header only. A run keeps a small pool of connections, one for each call while
    it lasts; a call that does not get through is retried on another within 60 s (the service restarts daily), then the model is told the
    library could not answer. Calls, answer size (1 MB) and calls at once are bounded.
  - `sefaria`: the Sefaria API.
- In a Hebrew research `read` gives the source-language text only, and English for a passage or
  segment with no source; its `translation` input adds the translation. The cut counts what is
  given, and the ledger holds what was shown. An English research reads both.
- The lead model (`lead.py`) plans, researches and writes. `DEEP_RESEARCH_MODEL` is Opus 5.6 by
  default. `DEEP_RESEARCH_MODEL_CHOICES` (Opus 5.6 and Sonnet 5.6; none when it is set but empty,
  or when only another model is set) lists what a person may choose in `preferences`, that default
  among them. A run takes the choice when it is created, for its plan, and again when it is
  started (`ResearchRun.model`); it does not go back to a model refused while planning. The worker
  refuses to start while a listed model has no price. An Opus whose first call the API refuses
  (400, 403, 404) gives way to Sonnet, once. A model that refuses a task (`stop_reason: refusal`)
  gives way to the other of the two, once, with a new task message that holds the notes and the
  passages opened; refused again, the run ends with what the notes hold. A refusal while a
  handed-in report waits for its correction starts nothing again: that report is the result.
  The run and the report's stats say which model led. The models the CLI falls back to by itself
  are priced in `model_pricing.json`.
- What a run searches with is the person's choice (`sources.py`, table `ResearchPreference`, all
  on by default): `pageindex` (the backend's word search, under either backend), `semantic`,
  `topics` and `dictionaries`; one of the first two stays on. It is copied to the run
  (`search_sources`) when the run is started; empty means all. Reading, browsing, links and
  resolving always come from the backend, so the worker needs it in every case.
  - `find` asks the enabled searches at once and merges them by reciprocal rank (k = 60), one
    line per ref, at most 30 (25 asked of the word search, 15 of search by meaning). Beside another, the word search has 8 s. Search by meaning
    (`/api/knn-search`) has 14 s a try, and one second try after a timeout, 502, 503 or 504 when
    the run has time for it; the other's results are held meanwhile. One that is slow or fails is
    named in the answer and the other stands, and the event says why (`searches[].failed`:
    `no_key`, `refused`, `slow`, `failed`). It needs `SEFARIA_API_KEY`. It can be held to one
    book (by its exact Sefaria title), not to a category.
  - The worker makes one search by meaning when it starts, and every 10 minutes while that does
    not work; the result is on its `ResearchWorker` row. `capability` shows it as `semanticCheck`
    to staff, and to all who may research where `DEEP_RESEARCH_SHOW_CHECKS=true` (previews).
  - `topic` and `dictionary` (`search.py`) exist only when switched on, and the prompt names
    them only then. Their answers are leads: only a passage that was read can be cited.
- `read` gives up to 52,000 characters of a passage. `links` counts the commentaries by work,
  lets them take turns in what it lists, and takes a `work` to list one. `resolve` offers close
  names when there is no such ref.
- While there is no address, or the service does not answer or refuses the token, the worker
  logs why, takes no run that needs the library and does not count as available, so research
  shows as unavailable. A stopped run is still ended.
- PageIndex gives no version titles: a passage has its Hebrew or Aramaic and its English text,
  reports leave the version out, and a translation found in it is labelled as from the library.
- Tables: `ResearchRun`, `ResearchEvent` (visible steps), `ResearchSource` (full text of each
  passage opened), `ResearchTrace` (the process of a
  recorded run), `ResearchPreference` (each
  person's choice of where to search), `ResearchRelayTurn` (the model turns of a wallet run) and
  `ResearchWorker` (heartbeat). The question and report are `ChatMessage` rows.
- The planner also names the run (`title`, "" if it gave none). Each source carries its book's
  Sefaria primary category (`category`): the `sefaria` backend's read gives it, otherwise
  `category.py` asks once per book beside the read, for at most 3 s, and "" stands for unknown.
- History carries `researchRunId` on a run's messages and `researchStatus` on list rows. Deleting
  a conversation deletes its research; the emptied run row stays for the daily limits.
  `manage.py purge_research` removes runs older than `RESEARCH_RETENTION_DAYS`; the report
  message stays.
- A later turn of the conversation is given the report, up to 40,000 characters.

### On the person's own AI account (`loop/relay.py`, `src/lib/researchWallet.js`)

A trial for staff. The research stays on the server, with the same tools, ledger and report
checks; only its model turns go to the person's account, through their page and the
[AI Wallet](https://tensorpass.app) browser extension (`window.aiwallet`, no package in the
widget). Planning and the guardrail stay on our key.

```text
worker --wallet -> stores a turn (ResearchRelayTurn) -> the page takes it (runs/<id>/turn)
page -> wallet.request('chat') on the person's account -> runs/<id>/turn/answer
worker --wallet -> runs the tools the answer asks for -> stores the next turn
```

- `DEEP_RESEARCH_WALLET=off|staff`, off by default. There is no `all`: staff means
  `DEEP_RESEARCH_STAFF_USER_IDS`, also when `DEEP_RESEARCH_MODE` is `all`. For anyone else
  `capability` has no `wallet` key and the turn addresses answer 404.
- The plan card names the account and, under the button, says that a Claude plan login used this
  way goes against Anthropic's terms. The server takes the account's name at the start; an
  answer from another account ends the run. The check is the page's, so it is no guarantee.
- The messages of each address are in `server/research/tests/wallet_fixtures.py`. One browser
  tab holds a run's turns; another may take over once it was quiet for 90 s.
- The page must stay open. One that is not heard from for
  `DEEP_RESEARCH_WALLET_PAGE_WAIT_SECONDS` (300) ends the run (`page_gone`). A long model answer
  does not, as the page says it is there every 10 s. The other two ends of its own are
  `wallet_limit` (the account's or the run's token limit) and `wallet_error`. With passages read
  the report is partial, else the run failed.
- Its limits are tokens, not dollars: `DEEP_RESEARCH_WALLET_MAX_TOKENS` (10M) a run. Time and
  tool calls are as for any run. Wallet runs count in `DEEP_RESEARCH_WALLET_MAX_ACTIVE_RUNS` (1)
  and in no other limit of runs at once or of dollars; they do count in the daily runs.
- Only `run_research_worker --wallet` takes them, so that one that waits for its page holds up
  no other research. It needs no Anthropic key. With the setting off, a normal worker ends
  whatever wallet runs are left, without a model.
- The stored turns hold the whole conversation with the model. They are deleted when the run
  ends, is deleted or is purged. Nothing of a wallet run goes to Braintrust, its plan included.
- What the account's provider receives: the research prompt, the question, the plan, the notes
  and every passage read, under that account's own terms.

**Turn it on** in the preview of the pull request that `server/scripts/serve.sh` names: set
`DEEP_RESEARCH_WALLET=staff` and the testers' ids in `DEEP_RESEARCH_STAFF_USER_IDS`, and
redeploy. `serve.sh` then migrates once and runs both workers. **Turn it off:** remove
`DEEP_RESEARCH_WALLET` (or set `off`) and redeploy.

**A tester** installs AI Wallet, connects one account and gives the site that account, not Auto.
The wallet allows a site 2,000,000 tokens a day by default, which one research will usually pass:
in the wallet's Settings, raise the daily token limit to 50,000,000 (10,000,000 at least). There
too, a longer automatic lock (up to 4 hours) saves unlocking it during a long research.

### Record of runs (`research/record.py`)

`DEEP_RESEARCH_BRAINTRUST_PROJECT` (empty, the default: off) names a Braintrust project that gets
one trace for each run created while it is set, after the run has ended in any way: the question,
the plan as proposed and as started, model, sources, every step, the refs of the passages opened
(not their text), the report, what the checks replaced or removed, cost, tokens, time, stop
reason, commit, and whether a follow-up was asked or a source sheet made (the trace is then sent
again, also when that happens while it is being sent). The person appears by the hashed id chat uses. Copying and downloading are not recorded.
Under each trace's root span is the run's **process**, to find what to optimise (`trace.py`, table
`ResearchTrace`): a child span for each turn of the model (tokens by kind, with cache writes by 5
min and 1 h when the API says, cost by the pricing file, stop reason, text, thinking text if any,
the tools it called), each tool call of the planner and the research (whole input, the first 4,000
characters of the answer, error, duration; for `find` the seconds and hits of each search), each
compaction of the context (tokens before and after, estimated cost) and each model loop (model,
effort, limits, how it ended, refusal category, the provider's cost, "go on" reminders). A tool span
sits under the turn that asked for it, when that can be told. A turn's context is as full as its
input, cache read and cache write together. A turn cut off by a stop has an estimated output
(`estimated`). A recorded run asks the API for summarized thinking, which goes to the turn's row and
nowhere else; other runs ask as before. Braintrust adds up the tokens and cost of all spans, so the
root span's metrics hold only what no child has (the guardrail, a provider's higher figure); the
run's whole cost and tokens are in its metadata. Spans are sent in requests of about 3 MB, with ids
made from the run and the row's `seq`, so sending again replaces them. Rows are written only for a
run that is to be recorded, beside the work and after each call has answered: a write that fails is
logged (type only) and the research goes on. Writing shares the worker's database thread, so the
database cuts off a statement of it after 2 s and the end of a loop waits at most 5 s for its rows.
So production, with the setting empty, keeps no process.

The worker sends it beside its work, each request limited to 10 s; a failure is logged (type and
status only) and tried again. It needs `BRAINTRUST_API_KEY`, and `BRAINTRUST_LOGGING_ENABLED=false`
turns it off too. Otherwise research text goes to no trace: the model loop and the guardrail run
outside tracing.

**Production:** leave the setting empty until a privacy decision is made. It sends what people
ask and are answered to a third party, where it outlives `purge_research`. Deleting a
conversation deletes its `ResearchTrace` rows at once and takes its root and child spans back from
Braintrust, but the latter only while the setting is still on. `purge_research` removes the rows
with their runs and takes nothing back from Braintrust; while the setting is on it keeps the empty
row of a deleted run until its spans are taken back.

`manage.py export_research_runs [--days N] [--no-trace]` writes the same records, of every run
still in the database (90 days), as JSON lines, each with its process under `trace` unless
`--no-trace`. It holds research text: keep the file as such.

**Production needs, beyond the web server:** a separate long-running worker process from the same
image, with the same database and keys and a writable temporary folder, and a daily
`purge_research` job. The worker also needs `PAGEINDEX_MCP_URL` and `PAGEINDEX_TOKEN` (a secret)
and network access to that service, or `DEEP_RESEARCH_BACKEND=sefaria`. Without a live worker
the widget shows research as unavailable.

**A Coolify PR preview** is one container, normally with only gunicorn and no `migrate`. The
exception is the preview of the pull request named by `PREVIEW_PR` in `server/scripts/serve.sh`:
research is on there for everyone signed in (`DEEP_RESEARCH_MODE` overrides that), and the worker
runs beside the web server. There `capability` shows the check of search by meaning, and runs are recorded in the
Braintrust project "Deep Research", each with its process. It first migrates the `research` app alone, because all previews share
one database. With `DEEP_RESEARCH_WALLET=staff` it runs a second worker there, `--wallet`.

## Directory Structure

```text
server/
├── chat/
│   ├── urls.py
│   ├── views.py                        # history / health / admin endpoints
│   ├── models.py
│   ├── serializers.py
│   ├── auth/
│   └── V2/
│       ├── views.py                    # SSE endpoint + feedback + prompt defaults
│       ├── anthropic_views.py          # Anthropic-compatible endpoint
│       ├── agent/
│       │   ├── __init__.py
│       │   ├── claude_service.py       # facade + wiring
│       │   ├── turn_orchestrator.py
│       │   ├── contracts.py
│       │   ├── guardrail_gate.py
│       │   ├── prompt_pipeline.py
│       │   ├── tool_runtime.py
│       │   ├── tool_executor.py
│       │   ├── tool_schemas.py
│       │   ├── sefaria_client.py
│       │   ├── sdk_options_builder.py
│       │   ├── sdk_runner.py
│       │   ├── trace_logger.py
│       │   ├── metrics_mapper.py
│       │   ├── tracing_runtime.py
│       │   ├── progress.py
│       │   └── helpers.py
│       ├── guardrail/
│       ├── prompts/
│       ├── logging/
│       ├── services/
│       └── summarization/
└── chatbot_server/
    └── settings.py

src/
├── components/
│   └── LCChatbot.svelte
├── lib/
│   ├── api.js
│   ├── session.js
│   ├── storage.js
│   └── markdown.js
└── main.js
```

## Environment and Config

### Required

```bash
ANTHROPIC_API_KEY=sk-...
BRAINTRUST_API_KEY=...
```

### Prompt + model config

```bash
BRAINTRUST_PROJECT="On Site Agent"   # optional, defaults as shown
CORE_PROMPT_SLUG=core-...
GUARDRAIL_PROMPT_SLUG=guardrail-checker

AGENT_MODEL=claude-sonnet-4-5-20250929
GUARDRAIL_MODEL=claude-haiku-4-5-20251001
SUMMARY_MODEL=claude-haiku-4-5-20251001
```

### Sefaria integration

```bash
SEFARIA_API_BASE_URL=http://127.0.0.1:8000
SEFARIA_AI_BASE_URL=https://ai.sefaria.org
SEFARIA_AI_TOKEN=...
```

### Optional runtime/debug

```bash
CLAUDE_SDK_DEBUG=1
```

## Design Principles

1. Keep the agent facade stable and move complexity into focused internal modules.
2. Preserve endpoint and contract compatibility while evolving internals.
3. Prefer tool-backed answers with transparent progress updates.
4. Maintain rolling summaries to reduce token costs across multi-turn conversations.
5. Keep observability first-class (traceability for prompts, tools, latency, and costs).
