# MCP tools for the Wiki for Torah

**Date:** 2026-12-29
**Status:** Implemented on `feat/wiki-tools`; needs the Sefaria-Project side (below) deployed first
**Replaces:** the storage part of PR 336 (the `findings` app). Nothing is stored in this repo.

## Goal

People save, find, edit and delete study skills and findings from Claude. The
[Wiki for Torah](https://github.com/Sefaria/torah-wiki) holds the only copy; this server is a client.

## How a call works

1. The person signs in to `/mcp/user` once, as today. The consent page has one more line, for the optional `wiki` scope.
2. On each personal tool call the MCP process mints its usual 5-minute `mcp` token and trades it at
   Sefaria (`POST /api/wiki/token`) for a 10-minute wiki token: read and write, never publish or review.
3. It calls the wiki with that token only. The wiki never sees a Sefaria credential, and Sefaria's API key never goes to the wiki.

The `mcp` token does not say which scopes were granted, so this server enforces `wiki`: the tools are
hidden from, and refused to, a sign-in without it.

## Tools

| Endpoint | Tools |
| --- | --- |
| `/mcp` and `/mcp/user`, no permission needed | `search_shared_findings`, `get_shared_skills` (reviewed items only) |
| `/mcp/user` with the `wiki` scope | `list_my_skills`, `get_skill`, `save_skill`, `update_skill`, `delete_skill`, `list_my_findings`, `get_finding`, `save_finding`, `update_finding`, `delete_finding` |

Code: `server/wiki/` (client, schemas, handlers), `WikiTool` in `server/mcp_server/tool.py`,
`get_wiki_token` in `sefaria_client.py`, the scope in `server/mcp_auth/`. The Library Assistant has none of these tools.

## Decisions

- **Everything saved is private.** Publishing is not offered: the token does not allow it.
- **Off by default.** Without `WIKI_API_URL` nothing changes.
- **A `wiki` request while Django has no `WIKI_API_URL` is granted without it**, not refused. The MCP
  process may be configured first, and refusing would stop every sign-in.
- **Saves carry a random `Idempotency-Key` and are retried once** when no answer came. Edits and deletes are not retried.
- **A token per call, not cached**, so a closed account stops at once.

## Turning it on

1. Deploy Sefaria-Project with `POST /api/wiki/token` and `POST /api/wiki/refs/check` (branch
   `feat/wiki-token`), and `SOCIAL_TOKEN_PRIVATE_KEYS` set. The wiki's `WIKI_JWKS_URL`, `WIKI_TOKEN_ISSUER` and `WIKI_CORE_ORIGIN` must name that same Sefaria.
2. Deploy this code everywhere with `WIKI_API_URL` unset, and let the rollout finish.
3. Set `WIKI_API_URL` on Django and on the MCP process.
4. People already connected keep their sheet tools. They disconnect and reconnect to get the wiki tools.

**Rolling back.** Code from before this change cannot refresh a sign-in granted `sheets wiki`: it answers 500, and
the client's retry then ends the sign-in. To turn the wiki off, unset `WIKI_API_URL` and keep this code. If the code itself
must go back, first set those grants' scope to `sheets`.
