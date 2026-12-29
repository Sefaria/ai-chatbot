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

Skills and findings tools (see "Skills and Findings" below): `search_findings` is on
`mcp`, `save_finding` only on the signed-in `mcp_user`. Neither is on the agent surface.

`save_asset` (see "Linked assets" below) is on `mcp_user` only, and only for a sign-in that
granted the optional `assets` OAuth scope (FastMCP hides it otherwise). Not on the agent surface.

Tool runtime behavior:

1. Emits `tool_start` and `tool_end` progress updates.
2. Records structured tool call metadata (`tool_name`, `tool_input`, preview output, error flag, latency).
3. Returns normalized content blocks back to the SDK loop.

## Skills and Findings

Plan and decisions: `docs/plans/2026-11-25-skills-store.md`.

**Skills** are Agent Skills directories in `server/skills_catalog/skills/<name>/`
(`SKILL.md` plus Markdown reference files). `catalog.yaml` (staff-owned) defines the
methods skills belong to, the authors, and authorization: a skill is served if its author
is authorized or the skill is listed under `authorized_skills`. `/mcp` and `/mcp/user`
serve every authorized skill with FastMCP 4.2's `SkillCatalogProvider` (MCP Skills
extension, SEP-2640: `skills/list`, `skills/get`, `skill://<name>/<file>` resources) and
`ResourcesAsTools` (`list_resources` / `read_resource` for clients without the
extension). `skills/list` needs the 2026-07-28 protocol; older clients read the same files
as resources. `python -m skills_catalog.validate` checks the catalog in CI.

**Findings** (`server/findings/`, Django app) are results learners chose to save:

```text
MCP client ──save_finding──► chatbot-mcp (/mcp/user, knows the user from the access token)
   1. validate_refs, then create the learner's sheet in Sefaria as the user (mcp token)
   2. POST /api/findings  Bearer <5-min write token, aud "findings", MCP_OAUTH_SIGNING_KEY>
        └► Django: check skill authorized → read the sheet back from Sefaria → owner must be
           the user → one FindingRef per segment of the sheet's expandedRefs, with the role
           of the cited source covering it (anchor / position / support)
Reader sidebar ──GET /api/findings/ref/<section>──► findings anchored there (anchor+position)
```

Shown publicly: findings not `hidden` whose skill is authorized now. `sync_findings`
(nightly) follows sheet edits and deletions; `hide_finding` is the staff takedown.
Browse pages live under `/findings/`.

## Linked assets

Plan: Sefaria-Project `LINKED_PANELS_AND_ASSETS_PLAN.md` (sections 5 to 7). An asset is an
interactive HTML page made in Claude that opens beside a text in the Sefaria reader, linked
both ways. The first-party skill `sefaria-linked-asset` (a *system* skill in `catalog.yaml`:
no method, no findings, may carry `references/shim.js`) teaches the manifest and the linking
protocol; `/mcp` and `/mcp/user` name it in their server instructions.

```text
MCP client ──save_asset──► chatbot-mcp (/mcp/user, access token with scope "sheets assets")
   1. POST {Sefaria}/api/social/token   X-Session-ID: <5-min mcp token>
        └► Sefaria issues a Social identity token marked via="mcp"
   2. POST {SOCIAL_API_BASE_URL}/api/v1/claude-assets  {html, assetId?, sourceUrl?, dryRun: true}
   3. the same without dryRun   (Bearer <Social token>; Social accepts via="mcp" only here)
   → asset link (the version's contentUrl), reader link (/<ref>?a2=<id>@<version>&link=2-1, the reader-next form)
```

With `SAVE_ASSETS_TO=sefaria` steps 1 to 3 become two posts to `{Sefaria}/api/assets` (the
Sefaria-Project app `library_assets`) with the `mcp` token itself; the bodies and answers are the
same, and the asset link becomes `/api/assets/<id>/open`.

Social's refusals (422 `asset.invalid` with `problems`, 429, 503, 404, 401/403) are passed
back as text. Code: `server/claude_assets/`; contract: sefaria-social specs 060 and 064.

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
| `/api/findings/ref/<ref>` | GET | Findings anchored at a section or segment (reader sidebar; `?roles=all` adds support) |
| `/api/findings` | GET / POST | Search (`ref`, `method`, `skill`, `q`, `limit`); POST records a finding (MCP write token) |
| `/api/findings/<id>` | GET | One finding |
| `/api/methods` | GET | Methods, their skills and finding counts |
| `/findings/…` | GET | Browse pages: methods, skills, passages, findings |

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
├── findings/                           # findings app: models, API, pages, tools, commands
├── skills_catalog/                     # skills, catalog.yaml, validator
├── mcp_server/                         # public and signed-in MCP endpoints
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
