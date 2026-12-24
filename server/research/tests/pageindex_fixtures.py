"""A stand-in for the sefaria-pageindex MCP service: a real MCP server on 127.0.0.1 that answers
with responses recorded from the real service (fixtures/pageindex/calls.json).

It is built as that service is (the mcp package's low-level server behind a bearer token), so
the tests go through the real transport.
"""

import contextlib
import json
import socket
import threading
import time
from pathlib import Path

import mcp_types as types
import uvicorn
from mcp.server import Server
from starlette.responses import JSONResponse

FIXTURES = Path(__file__).parent / "fixtures" / "pageindex"
TOKEN = "test-pageindex-token"
TOOLS = (
    "resolve_ref",
    "search_text",
    "route",
    "list_scopes",
    "get_structure",
    "get_content",
    "get_links",
)


def recorded() -> dict:
    calls = json.loads((FIXTURES / "calls.json").read_text(encoding="utf-8"))
    return {call_key(c["tool"], c["args"]): (c["text"], c["is_error"]) for c in calls}


def call_key(tool: str, args: dict) -> str:
    return f"{tool} {json.dumps(args, sort_keys=True, ensure_ascii=False)}"


class FakePageIndex:
    def __init__(self, answers: dict | None = None):
        self.answers = recorded() if answers is None else answers
        self.token = TOKEN
        self.mode = ""  # "", "oversize", "not_json", "wrong_shape", "tool_error", "hang"
        self.calls: list[tuple[str, dict]] = []
        self.authorizations: list[str] = []
        self.urls: list[str] = []
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        self._server = None
        self._thread = None

    def answer(self, tool: str, args: dict, value) -> None:
        """Make the service answer one call with `value`."""
        self.answers[call_key(tool, args)] = (json.dumps(value, ensure_ascii=False), False)

    def _app(self):
        async def list_tools(ctx, params):
            return types.ListToolsResult(
                tools=[types.Tool(name=n, input_schema={"type": "object"}) for n in TOOLS]
            )

        async def call_tool(ctx, params):
            args = dict(params.arguments or {})
            self.calls.append((params.name, args))
            if "Oversize 1" in args.values():
                text = json.dumps({"text": "x" * 3_000_000})
                return types.CallToolResult(content=[types.TextContent(type="text", text=text)])
            if "Hang 1" in args.values():
                import anyio

                await anyio.sleep(30)
            if "Slow 1" in args.values():
                import anyio

                await anyio.sleep(0.5)
            text, is_error = self.answers.get(
                call_key(params.name, args), (f"no fixture for {params.name}", True)
            )
            if self.mode == "oversize":
                text = json.dumps({"text": "x" * 3_000_000})
            elif self.mode == "not_json":
                text = "<html>not the service</html>"
            elif self.mode == "wrong_shape":
                text = json.dumps({"hits": 7, "text": ["x"], "items": "no", "links": [1]})
            elif self.mode == "tool_error":
                text, is_error = f"{params.name} failed: KeyError", True
            elif self.mode == "hang":
                import anyio

                await anyio.sleep(30)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=text)], is_error=is_error
            )

        app = Server("fake-pageindex", on_list_tools=list_tools, on_call_tool=call_tool)
        app = app.streamable_http_app(host="127.0.0.1")

        async def guarded(scope, receive, send):
            if scope["type"] == "http":
                header = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
                self.authorizations.append(header)
                self.urls.append(f"{scope['path']}?{scope['query_string'].decode()}")
                if self.token and header != f"Bearer {self.token}":
                    response = JSONResponse({"error": "a bearer token is required"}, 401)
                    await response(scope, receive, send)
                    return
            await app(scope, receive, send)

        return guarded

    def start(self) -> None:
        config = uvicorn.Config(
            self._app(),
            host="127.0.0.1",
            port=self.port,
            log_level="critical",
            timeout_graceful_shutdown=0,
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started:
            assert time.monotonic() < deadline, "the fake service did not start"
            time.sleep(0.01)

    def stop(self) -> None:
        if self._server:
            self._server.should_exit = True
            self._thread.join(10)
            self._server = None


@contextlib.contextmanager
def service(**kwargs):
    fake = FakePageIndex(**kwargs)
    fake.start()
    try:
        yield fake
    finally:
        fake.stop()
