# MCP analytics (2026-12-13)

Goal: the MCP dashboards answer whether to invest in a reader-style MCP, and show the
server's health. Decided by Yotam on 2026-12-13: two views (decision and health), client
app labels allowed (app name only, from a fixed list).

## Metrics (this branch)

- [x] `mcp_tool_calls_total` gains `client` and `surface`. The server is stateless, so a
      tool call never sees the handshake's `clientInfo`; `client` comes from the
      User-Agent, matched against `metrics.KNOWN_CLIENTS` (else `other`, or `unknown`
      with none). `surface` is `public`, `user` or `admin` by path.
- [x] `mcp_initialize_total{client,surface}` counts handshakes by declared
      `clientInfo.name`, through the same fixed list.
- [x] `mcp_tool_calls_in_flight` replaces `mcp_active_connections`, which only the old
      sefaria-mcp server emitted (the dashboard panel was always empty).
- [ ] Sefaria API latency per call (needs a hook in the shared `SefariaClient`).

## Dashboards (AppliedAI-Infrastructure, separate draft PR)

- [ ] Decision dashboard: unique clients, calls per tool and client, week-over-week
      growth, share of calls that failed.
- [ ] Health dashboard: latency p50/p95, error share by tool, in-flight calls.
- [ ] Stat panels use `increase()` over the range, not raw counters (they dropped on
      every replica restart).
- [ ] Alert rules for error share and latency.

Prometheus keeps 14 days, so longer trends need recording rules or another store.

## Skills over MCP (stacked on the labels branch)

- [x] Raise the pin to `fastmcp>=4.2.0,<5`, the first version with `fastmcp.skills.provider`.
- [x] Serve three instruction-only skills from `server/mcp_server/skills/` on the public `/mcp` surface only: `find-a-source`, `compare-commentaries` and `cite-correctly`.
- [x] Count `skills/list` and `skills/get` requests, and SKILL.md loads, by client and surface. The `skill` label is limited to the skills we serve, plus `other`.
- [x] Test that `/mcp` over stateless HTTP answers `server/discover` with the skills extension. Without that, Claude Code never asks for skills.
- Decision (Yotam, card Q9): no bundled scripts. Claude Code runs none and ignores `allowed-tools` for MCP-served skills, so each skill is steps that call existing tools.
- [ ] After deploy: check in Claude Code 2.1.331 or later that `Sefaria:find-a-source` loads, then add skill panels to the adoption dashboard.
