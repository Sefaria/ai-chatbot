"""Per-turn check of the tool list the agent can actually see (from the CLI's init message)."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("chat.agent")

#: Name of the in-process MCP server; claude_service, the options builder and the
#: orchestrator all build their `mcp__<name>__<tool>` names from this one value.
MCP_SERVER_NAME = "sefaria"


class ToolSurfaceError(RuntimeError):
    """The agent can see a tool that is not a Sefaria MCP tool (raised only when enforcing)."""


def check_effective_tools(
    init_data: dict[str, Any],
    mcp_server_name: str = MCP_SERVER_NAME,
    enforce: bool = False,
) -> bool | None:
    """Log the tools from the CLI's init message and report whether the surface is clean.

    Returns True when every tool is a Sefaria MCP tool, False when a foreign tool is
    visible, and None when the init message carries no tools list (logged as a warning).
    A foreign tool is logged at ERROR; it raises ToolSurfaceError only when `enforce` is set.
    """
    tools = init_data.get("tools") if isinstance(init_data, dict) else None
    if not isinstance(tools, list):
        logger.warning("Agent init message has no tools list; tool surface not checked")
        return None
    logger.info("Agent effective tools: %s", sorted(tools))
    prefix = f"mcp__{mcp_server_name}__"
    foreign = sorted(name for name in tools if not str(name).startswith(prefix))
    if not foreign:
        return True
    logger.error("Agent can see non-Sefaria tools: %s", foreign)
    if enforce:
        raise ToolSurfaceError(f"non-Sefaria tools visible to the agent: {foreign}")
    return False
