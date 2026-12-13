"""A user-stopped turn is logged as cancelled, not as a span error."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chat.V2.agent import claude_service
from chat.V2.agent.contracts import TurnCancelled


def _service(logging_enabled: bool):
    service = claude_service.ClaudeAgentService.__new__(claude_service.ClaudeAgentService)
    service.braintrust_logging_enabled = logging_enabled
    service._orchestrator = MagicMock()
    service._orchestrator.run_turn = AsyncMock(side_effect=TurnCancelled())
    return service


@pytest.mark.asyncio
async def test_cancelled_turn_logs_outcome_without_span_error():
    span = MagicMock()
    seen = {}

    def fake_traced(**_kwargs):
        def decorator(fn):
            async def wrapper(*a, **k):
                try:
                    seen["output"] = await fn(*a, **k)
                    return seen["output"]
                except BaseException:
                    seen["span_error"] = True
                    raise

            return wrapper

        return decorator

    with (
        patch.object(claude_service.braintrust, "traced", fake_traced),
        patch.object(claude_service.braintrust, "current_span", return_value=span),
    ):
        with pytest.raises(TurnCancelled):
            await _service(True).send_message(messages=[])

    assert "span_error" not in seen
    assert not isinstance(seen["output"], TurnCancelled)
    span.log.assert_called_once_with(output={"cancelled": True}, metadata={"outcome": "cancelled"})


@pytest.mark.asyncio
async def test_cancelled_turn_still_raises_without_logging():
    with pytest.raises(TurnCancelled):
        await _service(False).send_message(messages=[])
