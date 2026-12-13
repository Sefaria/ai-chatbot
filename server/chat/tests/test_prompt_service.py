"""Tests for PromptService - caching, Braintrust integration."""

import json
import logging
import time
from unittest.mock import MagicMock, patch

import pytest
from django.conf import settings

from chat.V2.prompts.prompt_service import (
    CorePrompt,
    PromptService,
    get_prompt_service,
    resolve_core_prompt_slug,
)


@pytest.fixture
def mock_braintrust() -> MagicMock:
    mock_bt = MagicMock()
    mock_prompt = MagicMock()
    mock_prompt.version = "bt_v1"
    mock_prompt.build.return_value = {
        "messages": [{"role": "system", "content": "Braintrust prompt content"}]
    }
    mock_bt.load_prompt.return_value = mock_prompt
    return mock_bt


@pytest.fixture
def service(mock_braintrust: MagicMock) -> PromptService:
    """Service with a mocked Braintrust client."""
    svc = PromptService(api_key="test-key")
    svc._braintrust_client = mock_braintrust
    return svc


@pytest.fixture
def service_short_ttl(mock_braintrust: MagicMock) -> PromptService:
    svc = PromptService(api_key="test-key", cache_ttl_seconds=1)
    svc._braintrust_client = mock_braintrust
    return svc


class TestCorePrompt:
    """Test CorePrompt dataclass."""

    def test_create_core_prompt(self) -> None:
        prompt = CorePrompt(text="System prompt", prompt_id="core-1", version="v1")
        assert prompt.text == "System prompt"
        assert prompt.prompt_id == "core-1"
        assert prompt.version == "v1"


class TestPromptServiceInit:
    """Test PromptService initialization."""

    def test_init_requires_api_key(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            with pytest.raises(RuntimeError, match="BRAINTRUST_API_KEY"):
                PromptService(api_key=None)

    def test_init_with_api_key(self) -> None:
        svc = PromptService(api_key="test_key")
        assert svc.api_key == "test_key"

    def test_init_custom_project_name(self) -> None:
        svc = PromptService(api_key="test-key", project_name="custom-project")
        assert svc.project_name == "custom-project"

    def test_init_default_project_name(self) -> None:
        with patch.dict("os.environ", {"BRAINTRUST_PROJECT": "env-project"}):
            svc = PromptService(api_key="test-key")
            assert svc.project_name == "env-project"

    def test_init_cache_ttl(self) -> None:
        svc = PromptService(api_key="test-key", cache_ttl_seconds=600)
        assert svc.cache_ttl == 600


class TestCaching:
    """Test prompt caching behavior."""

    def test_cache_hit(self, service: PromptService) -> None:
        prompt1 = service.get_core_prompt()
        prompt2 = service.get_core_prompt()
        assert prompt1.text == prompt2.text

    def test_cache_expiry_refetches(self, service_short_ttl: PromptService) -> None:
        """When cache expires, re-fetches from Braintrust."""
        service_short_ttl.get_core_prompt()
        with service_short_ttl._cache_lock:
            for key in service_short_ttl._cache:
                service_short_ttl._cache[key]["timestamp"] = time.time() - 10
        prompt = service_short_ttl.get_core_prompt()
        assert prompt.text == "Braintrust prompt content"

    def test_cache_expiry_raises_on_fetch_failure(self, service_short_ttl: PromptService) -> None:
        """When cache expires and re-fetch fails, raises error."""
        service_short_ttl.get_core_prompt()
        with service_short_ttl._cache_lock:
            for key in service_short_ttl._cache:
                service_short_ttl._cache[key]["timestamp"] = time.time() - 10
        service_short_ttl._braintrust_client.load_prompt.side_effect = Exception("API down")
        with pytest.raises(RuntimeError, match="Failed to fetch prompt"):
            service_short_ttl.get_core_prompt(prompt_id="no-repo-copy")

    def test_invalidate_cache_all(self, service_short_ttl: PromptService) -> None:
        service_short_ttl._cache["prompt_a:v1"] = {
            "prompt_obj": MagicMock(),
            "version": "v1",
            "timestamp": time.time(),
        }
        service_short_ttl._cache["prompt_b:v1"] = {
            "prompt_obj": MagicMock(),
            "version": "v1",
            "timestamp": time.time(),
        }
        service_short_ttl.invalidate_cache()
        assert len(service_short_ttl._cache) == 0

    def test_invalidate_cache_specific(self, service_short_ttl: PromptService) -> None:
        service_short_ttl._cache["prompt_a:v1"] = {
            "prompt_obj": MagicMock(),
            "version": "v1",
            "timestamp": time.time(),
        }
        service_short_ttl._cache["prompt_b:v1"] = {
            "prompt_obj": MagicMock(),
            "version": "v1",
            "timestamp": time.time(),
        }
        service_short_ttl.invalidate_cache("prompt_a")
        assert "prompt_a:v1" not in service_short_ttl._cache
        assert "prompt_b:v1" in service_short_ttl._cache


class TestBraintrustIntegration:
    """Test Braintrust prompt fetching (mocked)."""

    def test_fetch_prompt_object_success(self, mock_braintrust: MagicMock) -> None:
        svc = PromptService(api_key="test-key")
        svc._braintrust_client = mock_braintrust
        svc.project_name = "test-project"
        prompt_obj, version = svc._fetch_prompt_object("test_slug", "stable")
        assert prompt_obj is not None
        assert version == "bt_v1"

    def test_fetch_prompt_object_not_found(self, mock_braintrust: MagicMock) -> None:
        mock_braintrust.load_prompt.return_value = None
        svc = PromptService(api_key="test-key")
        svc._braintrust_client = mock_braintrust
        prompt_obj, version = svc._fetch_prompt_object("missing_slug", "stable")
        assert prompt_obj is None
        assert version == ""

    def test_fetch_prompt_object_error_propagates(self, mock_braintrust: MagicMock) -> None:
        mock_braintrust.load_prompt.side_effect = Exception("API Error")
        svc = PromptService(api_key="test-key")
        svc._braintrust_client = mock_braintrust
        with pytest.raises(Exception, match="API Error"):
            svc._fetch_prompt_object("test_slug", "stable")

    def test_empty_fetch_raises(self, mock_braintrust: MagicMock) -> None:
        """When Braintrust returns empty prompt, raises RuntimeError."""
        mock_braintrust.load_prompt.return_value = None
        svc = PromptService(api_key="test-key")
        svc._braintrust_client = mock_braintrust
        with pytest.raises(RuntimeError, match="returned empty"):
            svc.get_core_prompt(prompt_id="no-repo-copy")

    def test_fetch_error_raises(self, mock_braintrust: MagicMock) -> None:
        """When Braintrust fetch fails, raises RuntimeError."""
        mock_braintrust.load_prompt.side_effect = Exception("Network error")
        svc = PromptService(api_key="test-key")
        svc._braintrust_client = mock_braintrust
        with pytest.raises(RuntimeError, match="Failed to fetch prompt"):
            svc.get_core_prompt(prompt_id="no-repo-copy")


class TestPromptExtraction:
    """Test _extract_prompt_text method."""

    def test_extract_from_build_messages(self, service: PromptService) -> None:
        mock_prompt = MagicMock()
        mock_prompt.build.return_value = {
            "messages": [{"role": "system", "content": "System prompt here"}]
        }
        text = service._extract_prompt_text(mock_prompt)
        assert text == "System prompt here"

    def test_build_vars_passed_to_build(self, service: PromptService) -> None:
        """Template variables are forwarded to prompt.build()."""
        mock_prompt = MagicMock()
        mock_prompt.build.return_value = {
            "messages": [{"role": "system", "content": "Rendered with var"}]
        }
        service._extract_prompt_text(mock_prompt, response_format="format text")
        mock_prompt.build.assert_called_once_with(response_format="format text")


class TestBuildVarsIntegration:
    """Test build_vars flow through get_core_prompt."""

    def test_get_core_prompt_passes_build_vars(self, service: PromptService) -> None:
        """build_vars are forwarded through to prompt.build()."""
        prompt = service.get_core_prompt(build_vars={"response_format": "Use markdown"})
        assert prompt.text == "Braintrust prompt content"
        # Verify build was called with the vars
        mock_prompt = service._braintrust_client.load_prompt.return_value
        mock_prompt.build.assert_called_with(response_format="Use markdown")


class TestGetPromptService:
    """Test get_prompt_service singleton."""

    def test_returns_prompt_service(self) -> None:
        from chat.V2.prompts.prompt_service import reset_prompt_service

        reset_prompt_service()
        with patch.dict("os.environ", {"BRAINTRUST_API_KEY": "test-key"}):
            svc = get_prompt_service()
        assert isinstance(svc, PromptService)

    def test_returns_same_instance(self) -> None:
        from chat.V2.prompts.prompt_service import reset_prompt_service

        reset_prompt_service()
        with patch.dict("os.environ", {"BRAINTRUST_API_KEY": "test-key"}):
            service1 = get_prompt_service()
            service2 = get_prompt_service()
        assert service1 is service2


class TestCorePromptVersionTracking:
    """Test version tracking in core prompts."""

    def test_prompt_includes_version_info(self, service: PromptService) -> None:
        prompt = service.get_core_prompt()
        assert prompt.prompt_id == settings.CORE_PROMPT_SLUG
        assert prompt.version


class TestRepoFallback:
    """Braintrust down: serve the repo text for slugs that have one."""

    def test_falls_back_to_repo_text_with_log(self, mock_braintrust, caplog) -> None:
        mock_braintrust.load_prompt.side_effect = Exception("Network error")
        svc = PromptService(api_key="test-key")
        svc._braintrust_client = mock_braintrust
        prompt_logger = logging.getLogger("chat.prompts")
        prompt_logger.addHandler(caplog.handler)
        try:
            prompt = svc.get_core_prompt(build_vars={"response_format": "RF-TEXT"})
        finally:
            prompt_logger.removeHandler(caplog.handler)
        assert prompt.version == "repo-fallback"
        assert prompt.prompt_id == settings.CORE_PROMPT_SLUG
        assert "RF-TEXT" in prompt.text
        assert "{{response_format}}" not in prompt.text
        assert "serving the repo text" in caplog.text

    def test_no_repo_copy_still_raises(self, mock_braintrust) -> None:
        mock_braintrust.load_prompt.side_effect = Exception("Network error")
        svc = PromptService(api_key="test-key")
        svc._braintrust_client = mock_braintrust
        with pytest.raises(RuntimeError, match="Failed to fetch prompt"):
            svc.get_core_prompt(prompt_id="no-repo-copy")

    def test_missing_repo_file_is_skipped_with_a_clear_log(
        self, mock_braintrust, caplog, tmp_path, monkeypatch
    ) -> None:
        # core-v2 maps to core_v2_6.md, which does not exist until the sync script runs.
        monkeypatch.setattr("chat.V2.prompts.prompt_service.REPO_PROMPT_DIR", tmp_path)
        mock_braintrust.load_prompt.side_effect = Exception("Network error")
        svc = PromptService(api_key="test-key")
        svc._braintrust_client = mock_braintrust
        prompt_logger = logging.getLogger("chat.prompts")
        prompt_logger.addHandler(caplog.handler)
        try:
            with pytest.raises(RuntimeError, match="Failed to fetch prompt"):
                svc.get_core_prompt(prompt_id="core-v2")
        finally:
            prompt_logger.removeHandler(caplog.handler)
        assert "No repo fallback for prompt 'core-v2'" in caplog.text
        assert "core_v2_6.md is missing" in caplog.text

    def test_empty_repo_file_is_not_served(self, mock_braintrust, tmp_path, monkeypatch) -> None:
        (tmp_path / "core_v2_6.md").write_text("  \n")
        monkeypatch.setattr("chat.V2.prompts.prompt_service.REPO_PROMPT_DIR", tmp_path)
        mock_braintrust.load_prompt.side_effect = Exception("Network error")
        svc = PromptService(api_key="test-key")
        svc._braintrust_client = mock_braintrust
        with pytest.raises(RuntimeError, match="Failed to fetch prompt"):
            svc.get_core_prompt(prompt_id="core-v2")

    def test_live_text_wins_when_braintrust_is_up(self, service) -> None:
        assert service.get_core_prompt().text == "Braintrust prompt content"

    def test_outage_is_remembered_so_braintrust_is_not_called_every_turn(
        self, mock_braintrust
    ) -> None:
        mock_braintrust.load_prompt.side_effect = Exception("Network error")
        svc = PromptService(api_key="test-key")
        svc._braintrust_client = mock_braintrust
        for _ in range(3):
            assert svc.get_core_prompt().version == "repo-fallback"
        assert mock_braintrust.load_prompt.call_count == 1

    def test_braintrust_is_tried_again_after_the_fallback_window(self, mock_braintrust) -> None:
        mock_braintrust.load_prompt.side_effect = Exception("Network error")
        svc = PromptService(api_key="test-key")
        svc._braintrust_client = mock_braintrust
        svc.get_core_prompt()
        mock_braintrust.load_prompt.side_effect = None
        mock_braintrust.load_prompt.return_value.build.return_value = {
            "messages": [{"role": "system", "content": "live again"}]
        }
        svc._fallback_until[f"{settings.CORE_PROMPT_SLUG}:stable"] = time.time() - 1
        assert svc.get_core_prompt().text == "live again"

    def test_fallback_keeps_build_vars_per_call(self, mock_braintrust) -> None:
        mock_braintrust.load_prompt.side_effect = Exception("Network error")
        svc = PromptService(api_key="test-key")
        svc._braintrust_client = mock_braintrust
        first = svc.get_core_prompt(build_vars={"response_format": "ONE"})
        second = svc.get_core_prompt(build_vars={"response_format": "TWO"})
        assert "ONE" in first.text and "TWO" in second.text

    def test_sync_script_and_server_share_one_slug_map(self) -> None:
        import importlib.util

        from chat.V2.prompts.prompt_service import REPO_PROMPT_DIR, REPO_PROMPT_FILES

        path = REPO_PROMPT_DIR.parent / "sync_from_braintrust.py"
        spec = importlib.util.spec_from_file_location("sync_from_braintrust", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert module.LIVE_PROMPTS == REPO_PROMPT_FILES
        assert module.LIVE_PROMPTS == json.loads((REPO_PROMPT_DIR / "slugs.json").read_text())


class TestSlugAllowList:
    def test_default_and_blank_resolve_to_default(self) -> None:
        assert resolve_core_prompt_slug("") == settings.CORE_PROMPT_SLUG
        assert resolve_core_prompt_slug(None) == settings.CORE_PROMPT_SLUG
        assert resolve_core_prompt_slug(settings.CORE_PROMPT_SLUG) == settings.CORE_PROMPT_SLUG

    def test_arbitrary_slug_falls_back_to_default(self) -> None:
        assert resolve_core_prompt_slug("attacker-prompt") == settings.CORE_PROMPT_SLUG

    def test_allow_listed_slug_passes(self, settings) -> None:
        settings.PROMPT_SLUG_ALLOWLIST = ("core-v2",)
        assert resolve_core_prompt_slug(" core-v2 ") == "core-v2"

    def test_verified_staff_may_use_any_slug(self) -> None:
        assert resolve_core_prompt_slug("attacker-prompt", staff=True) == "attacker-prompt"
        assert resolve_core_prompt_slug("", staff=True) == settings.CORE_PROMPT_SLUG

    def test_default_allow_list_keeps_slugs_existing_clients_send(self) -> None:
        # No override: the shipped default. core-v2 is the live v2 core prompt that
        # clients and evals select; it must not silently fall back to core-8fbc.
        assert "core-v2" in settings.PROMPT_SLUG_ALLOWLIST
        assert resolve_core_prompt_slug("core-v2") == "core-v2"
