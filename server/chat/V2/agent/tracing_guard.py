"""Thread-local guard to suppress Braintrust span creation.

The braintrust SDK wrapper (`setup_claude_agent_sdk`) patches the Claude Agent
SDK globally — once per process, irreversible.  To prevent load-test requests
from generating spans we intercept `braintrust.logger.start_span` with a
thread-local check: when the calling thread has `suppress=True`, every
`start_span` call returns `NOOP_SPAN` instead of creating a real span.

Usage:
    from .tracing_guard import install_tracing_guard, suppress_tracing

    install_tracing_guard()          # once at process startup

    with suppress_tracing():         # in a load-test thread
        ...                          # all start_span calls → NOOP_SPAN
"""

from __future__ import annotations

import threading
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from braintrust.logger import NOOP_SPAN
from braintrust.logger import start_span as _original_start_span

_thread_state = threading.local()
_installed = False

#: The customer conversation id of the turn being traced. Every span written
#: while it is set carries it as metadata.session_id; the Claude Agent run id
#: the SDK wrapper writes under that key is moved to metadata.agent_session_id.
#: `None` means no conversation context is active (spans are left untouched);
#: an empty string means a turn is active but has no conversation id.
_conversation_session_id: ContextVar[str | None] = ContextVar(
    "conversation_session_id", default=None
)


def remap_session_metadata(metadata: dict[str, Any] | None) -> dict[str, Any] | None:
    """Make metadata.session_id the conversation id, keeping the agent run id apart."""
    conversation_id = _conversation_session_id.get()
    if conversation_id is None or metadata is None:
        return metadata
    remapped = dict(metadata)
    agent_run_id = remapped.get("session_id")
    if agent_run_id is not None and agent_run_id != conversation_id:
        remapped["agent_session_id"] = agent_run_id
    if conversation_id:
        remapped["session_id"] = conversation_id
    else:
        # No conversation id: never let the agent run id pose as one.
        remapped.pop("session_id", None)
    return remapped


def _wrap_span_log(span: Any) -> None:
    original_log = span.log

    def log(**event: Any) -> None:
        if event.get("metadata"):
            event["metadata"] = remap_session_metadata(event["metadata"])
        return original_log(**event)

    span.log = log


def _guarded_start_span(*args, **kwargs):
    """Drop-in replacement for `braintrust.logger.start_span`.

    Returns NOOP_SPAN when tracing is suppressed for the current thread.
    """
    if getattr(_thread_state, "suppress", False):
        return NOOP_SPAN
    if _conversation_session_id.get() is not None:
        kwargs["metadata"] = remap_session_metadata(kwargs.get("metadata") or {})
        span = _original_start_span(*args, **kwargs)
        if span is not NOOP_SPAN:
            _wrap_span_log(span)
        return span
    return _original_start_span(*args, **kwargs)


def install_tracing_guard() -> None:
    """Monkey-patch `start_span` in the braintrust logger and wrapper modules.

    Safe to call multiple times — only patches once.
    """
    global _installed
    if _installed:
        return

    import braintrust.logger as _bt_logger_mod

    _bt_logger_mod.start_span = _guarded_start_span

    # The SDK wrapper imports start_span directly — patch it there too.
    try:
        import braintrust.wrappers.claude_agent_sdk._wrapper as _wrapper_mod

        _wrapper_mod.start_span = _guarded_start_span
    except (ImportError, AttributeError):
        pass

    try:
        import braintrust.integrations.claude_agent_sdk.tracing as _sdk_tracing_mod

        _sdk_tracing_mod._bt_start_span = _guarded_start_span
    except (ImportError, AttributeError):
        pass

    _installed = True


@contextmanager
def suppress_tracing() -> Generator[None, None, None]:
    """Context manager that suppresses all Braintrust span creation in this thread."""
    _thread_state.suppress = True
    try:
        yield
    finally:
        _thread_state.suppress = False


@contextmanager
def conversation_session(session_id: str | None) -> Generator[None, None, None]:
    """Stamp spans started in this context with the conversation id."""
    token = _conversation_session_id.set(session_id or "")
    try:
        yield
    finally:
        _conversation_session_id.reset(token)
