from unittest.mock import MagicMock

import pytest

from chat.V2.personalization.llm import (
    AnthropicLLMClient,
    FakeLLMClient,
    estimate_cost,
)


def test_estimate_cost_prefix_match():
    assert estimate_cost("claude-haiku-4-5-20251001", 1_000_000, 1_000_000) == pytest.approx(6.0)
    assert estimate_cost("claude-haiku-5-5", 1_000_000, 1_000_000) == pytest.approx(0.6)
    assert estimate_cost("claude-haiku-5-5", 1_000_000, 0) == pytest.approx(0.10)
    assert estimate_cost("claude-haiku-5-5", 0, 1_000_000) == pytest.approx(0.50)
    assert estimate_cost("claude-sonnet-4-6", 1_000_000, 0) == pytest.approx(3.0)
    assert estimate_cost("claude-sonnet-5-5", 0, 1_000_000) == pytest.approx(10.0)
    assert estimate_cost("unknown-model", 100, 100) == 0.0


def test_fake_client_counts_tokens_as_quarter_of_characters():
    client = FakeLLMClient(lambda system, user: "x" * 40)
    result = client.complete(system="s" * 80, user="u" * 40, model="claude-haiku-5-5")
    assert (result.text, result.input_tokens, result.output_tokens) == ("x" * 40, 30, 10)
    assert client.calls[0]["model"] == "claude-haiku-5-5"


def test_anthropic_client_reads_usage_from_a_mocked_response():
    response = MagicMock()
    response.content = [MagicMock(type="text", text='{"updates": []}')]
    response.usage = MagicMock(
        input_tokens=100,
        cache_creation_input_tokens=20,
        cache_read_input_tokens=30,
        output_tokens=7,
    )
    anthropic = MagicMock()
    anthropic.messages.create.return_value = response
    result = AnthropicLLMClient(client=anthropic).complete(
        system="S", user="U", model="claude-haiku-4-5", max_tokens=50
    )
    assert (result.text, result.input_tokens, result.output_tokens) == ('{"updates": []}', 150, 7)
    kwargs = anthropic.messages.create.call_args.kwargs
    assert kwargs["system"] == "S" and kwargs["messages"] == [{"role": "user", "content": "U"}]
    assert kwargs["max_tokens"] == 50 and kwargs["model"] == "claude-haiku-4-5"
