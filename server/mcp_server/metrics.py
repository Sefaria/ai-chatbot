"""Prometheus metrics for the public MCP server.

Metric names and buckets match the old standalone ``sefaria-mcp`` server, so the
same dashboards can show both servers while they run side by side. Every series
also carries ``server="chatbot-mcp"`` so this server's traffic can be told apart
from the old one's (which has no ``server`` label) during the deprecation.
prometheus_client has no const labels, so ``server`` is an ordinary label that
``labels()`` always fills in.
"""

import logging
import os

from prometheus_client import Counter, Gauge, Histogram, start_http_server

logger = logging.getLogger("mcp_server.metrics")

DEFAULT_METRICS_PORT = 9090
SERVER = "chatbot-mcp"

# Which MCP app made a call, from a fixed list so the series count stays small. Matched
# in order against the User-Agent (tool calls) or the declared clientInfo name (initialize):
# the server is stateless, so a tool call never sees the handshake's clientInfo.
# An app name only: nothing here identifies a person.
KNOWN_CLIENTS = (
    ("claude", "claude"),
    ("cursor", "cursor"),
    ("chatgpt", "chatgpt"),
    ("openai", "chatgpt"),
    ("windsurf", "windsurf"),
    ("codeium", "windsurf"),
    ("visual studio code", "vscode"),
    ("vscode", "vscode"),
    ("copilot", "vscode"),
    ("gemini", "gemini"),
    ("inspector", "inspector"),
    ("mcp-remote", "mcp-remote"),
    ("n8n", "n8n"),
    ("python", "library"),
    ("httpx", "library"),
    ("node", "library"),
    ("axios", "library"),
)

# The endpoint a request reached; anything without an HTTP request (in-process tests) is unknown.
SURFACES = {"/mcp": "public", "/mcp/user": "user", "/mcp/admin": "admin"}


def client_label(raw: str | None) -> str:
    """Map a User-Agent or clientInfo name to a KNOWN_CLIENTS value, ``other`` or ``unknown``."""
    if not raw:
        return "unknown"
    lowered = raw.lower()
    return next((name for needle, name in KNOWN_CLIENTS if needle in lowered), "other")


def surface_label(path: str | None) -> str:
    if path is None:
        return "unknown"
    return SURFACES.get(path.rstrip("/") or "/", "other")


tool_calls_total = Counter(
    "mcp_tool_calls_total",
    "Total number of MCP tool calls",
    ["server", "tool_name", "status", "client", "surface"],
)

initialize_total = Counter(
    "mcp_initialize_total",
    "MCP initialize handshakes, by declared client app",
    ["server", "client", "surface"],
)

tool_calls_in_flight = Gauge(
    "mcp_tool_calls_in_flight",
    "MCP tool calls running now",
    ["server"],
)

skill_requests_total = Counter(
    "mcp_skill_requests_total",
    "skills/list and skills/get requests, by client app",
    ["server", "method", "client", "surface"],
)

skill_loads_total = Counter(
    "mcp_skill_loads_total",
    "Reads of a skill's SKILL.md (the client loading it), by skill and client app",
    ["server", "skill", "client", "surface"],
)

tool_duration_seconds = Histogram(
    "mcp_tool_duration_seconds",
    "Duration of MCP tool calls in seconds",
    ["server", "tool_name"],
)

tool_payload_bytes = Histogram(
    "mcp_tool_payload_bytes",
    "Size of MCP tool response payloads in bytes",
    ["server", "tool_name"],
    buckets=[100, 1000, 10000, 100000, 1000000, 10000000],
)

errors_total = Counter(
    "mcp_errors_total",
    "Total number of MCP errors",
    ["server", "tool_name", "error_type"],
)


def labels(metric, **values):
    """``metric.labels(...)`` with this server's ``server`` label filled in."""
    return metric.labels(server=SERVER, **values)


def metrics_port() -> int:
    return int(os.environ.get("SEFARIA_MCP_METRICS_PORT", DEFAULT_METRICS_PORT))


def start_metrics_server(port: int | None = None) -> None:
    """Start the Prometheus endpoint on its own port, never fatally."""
    port = port if port is not None else metrics_port()
    try:
        start_http_server(port)
        logger.info("Prometheus metrics listening on :%s", port)
    except OSError as exc:
        logger.warning("Skipping metrics server on port %s: %s", port, exc)
