"""prompts/core.py and prompts/response_format.py push the active model profile's prompt."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load_utilities():
    spec = importlib.util.spec_from_file_location(
        "prompts_utilities_under_test", ROOT / "prompts" / "utilities.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def push(monkeypatch):
    """Run a push script's entry point against a mocked Braintrust client."""
    for var in ("ANSWER_MODEL_PROFILE", "PROMPT_SLUG_OVERRIDE", "AGENT_MODEL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("BRAINTRUST_PUSH_TARGET", "prod")
    project = MagicMock()
    fake = SimpleNamespace(projects=SimpleNamespace(create=MagicMock(return_value=project)))
    monkeypatch.setitem(__import__("sys").modules, "braintrust", fake)
    utilities = _load_utilities()

    def run(kind, *args):
        assert utilities.push_profile_prompt(kind, list(args)) == 0
        return project.prompts.create.call_args.kwargs

    run.project = project
    return run


@pytest.mark.parametrize(
    "kind,slug,file",
    [
        ("core", "core-8fbc", "core.md"),
        ("response_format", "response-format", "response_format.md"),
    ],
)
def test_default_profile_pushes_exactly_what_the_scripts_pushed_before(push, kind, slug, file):
    kwargs = push(kind)
    assert kwargs["slug"] == slug
    assert kwargs["prompt"] == (ROOT / "prompts" / "prompt_text" / file).read_text()
    assert kwargs["model"] == "claude-sonnet-4-6"
    assert kwargs["params"] == {"temperature": 0.7, "max_tokens": 8000}
    assert kwargs["name"] in ("Core", "Response Format")
    push.project.publish.assert_called_once()


def test_sandbox_override_still_wins_and_marks_the_name(push, monkeypatch):
    monkeypatch.delenv("BRAINTRUST_PUSH_TARGET")
    monkeypatch.setenv("PROMPT_SLUG_OVERRIDE", "core-8fbc-me-test")
    kwargs = push("core")
    assert kwargs["slug"] == "core-8fbc-me-test"
    assert kwargs["name"] == "[test] Core"


def test_push_is_refused_without_sandbox_slug_or_prod_target(push, monkeypatch):
    monkeypatch.delenv("BRAINTRUST_PUSH_TARGET")
    assert _load_utilities().push_profile_prompt("core", []) == 2
    push.project.prompts.create.assert_not_called()


@pytest.mark.parametrize(
    "kind,slug,file",
    [
        ("core", "core-sonnet55-sandbox", "core_sonnet55.md"),
        (
            "response_format",
            "response-format-sonnet55-sandbox",
            "response_format_sonnet55.md",
        ),
    ],
)
def test_sonnet_5_5_profile_pushes_its_own_file_to_its_own_slug(
    push, monkeypatch, kind, slug, file
):
    monkeypatch.delenv("BRAINTRUST_PUSH_TARGET")
    monkeypatch.setenv("PROMPT_SLUG_OVERRIDE", slug)
    kwargs = push(kind, "--profile", "sonnet-5-5")
    assert kwargs["slug"] == slug
    assert kwargs["prompt"] == (ROOT / "prompts" / "prompt_text" / file).read_text()
    assert kwargs["model"] == "claude-sonnet-5-5"
    assert kwargs["params"] == {"max_tokens": 8000}  # no sampling params on 5.x


def test_profile_comes_from_the_env_when_no_argument_is_given(push, monkeypatch):
    monkeypatch.setenv("ANSWER_MODEL_PROFILE", "sonnet-5-5")
    assert push("core")["slug"] == "core-sonnet55-sandbox"


# Source of the v2.6 prompts: Mickey's doc "LA System Prompt Review — Nov 2026".
# The sonnet-5-5 files must stay byte for byte equal to it; a change needs a new eval round.
_V26_SHA256 = {
    "core_sonnet55.md": "4e0e604bedf653bcf99df983d94d35a790e5d631c9d718242ade4295af318257",
    "response_format_sonnet55.md": "29c72154c575788ebd03de206112da5c551debd11aa75a8a2975788719507297",
}


@pytest.mark.parametrize("file,digest", sorted(_V26_SHA256.items()))
def test_sonnet55_prompt_files_match_the_v2_6_text_byte_for_byte(file, digest):
    import hashlib

    data = (ROOT / "prompts" / "prompt_text" / file).read_bytes()
    assert hashlib.sha256(data).hexdigest() == digest
