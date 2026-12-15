"""Tests for BraintrustTraceLogger origin logging."""

from unittest.mock import AsyncMock, MagicMock

from chat.V2.agent.contracts import MessageContext
from chat.V2.agent.trace_logger import BraintrustTraceLogger


class TestTraceLoggerOrigin:
    """Test that BraintrustTraceLogger logs origin metadata and dev tag."""

    def setup_method(self):
        self.logger = BraintrustTraceLogger()
        self.span = MagicMock()

    def test_non_prod_origin_logs_dev_tag(self):
        ctx = MessageContext(origin="local")
        self.logger.log_input(bt_span=self.span, user_message="hi", context=ctx, model="test")
        call_kwargs = self.span.log.call_args[1]
        assert call_kwargs["metadata"]["origin"] == "local"
        assert call_kwargs["tags"] == ["dev"]

    def test_prod_origin_logs_no_tag(self):
        ctx = MessageContext(origin="sefaria-production")
        self.logger.log_input(bt_span=self.span, user_message="hi", context=ctx, model="test")
        call_kwargs = self.span.log.call_args[1]
        assert call_kwargs["metadata"]["origin"] == "sefaria-production"
        assert "tags" not in call_kwargs

    def test_origin_always_in_metadata(self):
        ctx = MessageContext(origin="eval-runner")
        self.logger.log_input(bt_span=self.span, user_message="hi", context=ctx, model="test")
        call_kwargs = self.span.log.call_args[1]
        assert call_kwargs["metadata"]["origin"] == "eval-runner"

    def test_no_origin_logs_dev_tag(self):
        ctx = MessageContext(origin=None)
        self.logger.log_input(bt_span=self.span, user_message="hi", context=ctx, model="test")
        call_kwargs = self.span.log.call_args[1]
        assert call_kwargs["tags"] == ["dev"]

    def test_user_id_logged_when_present(self):
        ctx = MessageContext(origin="sefaria-production", user_id="user_abc123")
        self.logger.log_input(bt_span=self.span, user_message="hi", context=ctx, model="test")
        call_kwargs = self.span.log.call_args[1]
        assert call_kwargs["metadata"]["user_id"] == "user_abc123"

    def test_user_id_omitted_when_absent(self):
        ctx = MessageContext(origin="sefaria-production", user_id=None)
        self.logger.log_input(bt_span=self.span, user_message="hi", context=ctx, model="test")
        call_kwargs = self.span.log.call_args[1]
        assert "user_id" not in call_kwargs["metadata"]

    def test_turn_number_logged_when_set(self):
        ctx = MessageContext(origin="sefaria-production", turn_number=3)
        self.logger.log_input(bt_span=self.span, user_message="hi", context=ctx, model="test")
        call_kwargs = self.span.log.call_args[1]
        assert call_kwargs["metadata"]["turn_number"] == 3

    def test_turn_number_omitted_when_none(self):
        ctx = MessageContext(origin="sefaria-production", turn_number=None)
        self.logger.log_input(bt_span=self.span, user_message="hi", context=ctx, model="test")
        call_kwargs = self.span.log.call_args[1]
        assert "turn_number" not in call_kwargs["metadata"]


class TestTraceLoggerPromptMetadata:
    """Test that log_prompt_metadata includes route."""

    def setup_method(self):
        self.logger = BraintrustTraceLogger()
        self.span = MagicMock()

    def _call(self, route="discovery"):
        self.logger.log_prompt_metadata(
            bt_span=self.span,
            core_prompt_id="prompt-slug",
            core_prompt_version="abc123",
            system_prompt_in_options=True,
            summary_included=False,
            route=route,
        )
        return self.span.log.call_args[1]

    def test_route_logged_in_metadata(self):
        call_kwargs = self._call(route="translation")
        assert call_kwargs["metadata"]["route"] == "translation"

    def test_route_discovery_logged(self):
        call_kwargs = self._call(route="discovery")
        assert call_kwargs["metadata"]["route"] == "discovery"


class TestTraceFields:
    """Y6 fields: language, topics_eligible, link_validation, error_kind, effective model."""

    def setup_method(self):
        self.logger = BraintrustTraceLogger()
        self.span = MagicMock()

    def _input_metadata(self, text="hi", **ctx):
        context = MessageContext(**ctx)
        self.logger.log_input(bt_span=self.span, user_message=text, context=context, model="m")
        return self.span.log.call_args[1]["metadata"]

    def test_language_detected(self):
        assert self._input_metadata("שלום")["language"] == "he"
        assert self._input_metadata("hello")["language"] == "en"

    def test_topics_eligible_only_for_prod_non_staff(self):
        assert self._input_metadata(origin="sefaria-production")["topics_eligible"] is True
        assert (
            self._input_metadata(origin="sefaria-production", is_staff=True)["topics_eligible"]
            is False
        )
        assert self._input_metadata(origin="localhost")["topics_eligible"] is False

    def test_link_validation_fallback_clears_topics_eligible(self):
        self.logger.log_link_validation(
            bt_span=self.span, status="fallback", repair_attempts=2, issue_count=1
        )
        metadata = self.span.log.call_args[1]["metadata"]
        assert metadata["link_validation"] == "fallback"
        assert metadata["topics_eligible"] is False

    def test_link_validation_pass_keeps_topics_eligible_untouched(self):
        self.logger.log_link_validation(
            bt_span=self.span, status="pass", repair_attempts=0, issue_count=0
        )
        metadata = self.span.log.call_args[1]["metadata"]
        assert metadata["link_validation"] == "pass"
        assert "topics_eligible" not in metadata

    def test_error_kind_logged(self):
        self.logger.log_error(bt_span=self.span, exc=TimeoutError("slow"), latency_ms=5)
        metadata = self.span.log.call_args[1]["metadata"]
        assert metadata["error_kind"] == "TimeoutError"
        assert metadata["topics_eligible"] is False

    def test_effective_model_logged(self):
        self.logger.log_prompt_metadata(
            bt_span=self.span,
            core_prompt_id="p",
            core_prompt_version="v",
            system_prompt_in_options=True,
            summary_included=False,
            route="discovery",
            effective_model="claude-x",
        )
        assert self.span.log.call_args[1]["metadata"]["effective_model"] == "claude-x"


class TestValidatorSpan:
    def test_validator_runs_in_its_own_span(self):
        import asyncio

        from chat.V2.agent.turn_orchestrator import TurnOrchestrator

        parent = MagicMock()
        validator = MagicMock()
        validator.validate_response = AsyncMock(return_value=MagicMock(is_valid=True, issues=[]))
        result = asyncio.run(TurnOrchestrator._validate_links(parent, validator, "text"))
        assert result.is_valid
        parent.start_span.assert_called_once_with(name="link_validator", type="task")
        parent.start_span.return_value.end.assert_called_once()


class TestIneligibleTurns:
    """Cancelled turns and turns that end in an exception are not Topics-eligible."""

    def _orchestrator(self, guardrail_error=None):
        from chat.V2.agent.turn_orchestrator import TurnOrchestrator

        guardrail = MagicMock(run_guardrail=AsyncMock(side_effect=guardrail_error))
        return TurnOrchestrator(
            model="m",
            mcp_server_name="s",
            prompt_service=MagicMock(),
            create_mcp_server=MagicMock(),
            tool_runtime=MagicMock(),
            options_builder=MagicMock(),
            sdk_runner=MagicMock(),
            guardrail_gate=guardrail,
            router=MagicMock(run_router=AsyncMock(return_value=None)),
            trace_logger=BraintrustTraceLogger(),
        )

    def _run(self, orchestrator, span, should_cancel=None):
        import asyncio
        from unittest.mock import patch

        from chat.V2.agent import turn_orchestrator
        from chat.V2.agent.contracts import ConversationMessage

        with patch.object(turn_orchestrator, "current_span", return_value=span):
            asyncio.run(
                orchestrator.run_turn(
                    messages=[ConversationMessage(role="user", content="hi")],
                    core_prompt_id=None,
                    on_progress=None,
                    context=MessageContext(origin="sefaria-production"),
                    should_cancel=should_cancel,
                )
            )

    def _eligibility(self, span):
        values = [
            c.kwargs["metadata"]["topics_eligible"]
            for c in span.log.call_args_list
            if "topics_eligible" in (c.kwargs.get("metadata") or {})
        ]
        return values[-1]

    def test_exception_clears_topics_eligible(self):
        import pytest

        span = MagicMock()
        with pytest.raises(RuntimeError):
            self._run(self._orchestrator(RuntimeError("boom")), span)
        assert self._eligibility(span) is False

    def test_cancelled_turn_clears_topics_eligible(self):
        import pytest

        from chat.V2.agent import TurnCancelled

        span = MagicMock()
        calls = iter([False, True])
        with pytest.raises(TurnCancelled):
            # Past the first checkpoint, so log_input already set it to True.
            self._run(self._orchestrator(), span, should_cancel=lambda: next(calls))
        assert self._eligibility(span) is False
