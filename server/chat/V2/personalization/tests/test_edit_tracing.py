"""Profile edits traced to their own Braintrust project. Fake logger, made-up text only."""

import sys
import types

import pytest

from chat.V2.personalization import profile_edit, tracing
from chat.V2.personalization.profile_edit import edit_profile

from .test_profile_edit import USER, edit_model, put_interests

pytestmark = pytest.mark.django_db


class RecordingLogger:
    def __init__(self, fail=False):
        self.events: list[dict] = []
        self.fail = fail

    def log(self, **event):
        self.attempts = getattr(self, "attempts", 0) + 1
        if self.fail:
            raise RuntimeError("braintrust down")
        self.events.append(event)


@pytest.fixture
def edit_logger(monkeypatch):
    bt = RecordingLogger()
    monkeypatch.setattr(tracing, "get_edit_logger", lambda: bt)
    return bt


def test_off_unless_a_project_is_named(monkeypatch, settings):
    settings.BRAINTRUST_LOGGING_ENABLED = True
    monkeypatch.delenv(tracing.EDIT_PROJECT_ENV, raising=False)
    assert tracing.get_edit_logger() is None


def test_the_edit_logger_never_becomes_the_current_logger(monkeypatch, settings):
    settings.BRAINTRUST_LOGGING_ENABLED = True
    monkeypatch.setenv(tracing.EDIT_PROJECT_ENV, "LA Profile Edits")
    monkeypatch.setenv("BRAINTRUST_API_KEY", "test-key")
    calls = []
    fake = types.SimpleNamespace(init_logger=lambda **kw: calls.append(kw) or object())
    monkeypatch.setitem(sys.modules, "braintrust", fake)
    monkeypatch.setattr(tracing, "_edit_loggers", {})
    first = tracing.get_edit_logger()
    assert first is not None and tracing.get_edit_logger() is first
    assert calls == [{"project": "LA Profile Edits", "api_key": "test-key", "set_current": False}]


def test_an_applied_edit_is_traced_with_its_text(edit_logger):
    put_interests()
    llm = edit_model(
        {
            "status": "applied",
            "reason": "Done.",
            "sections": [
                {"key": "current_interests", "heading": "x", "body": "You study Mishnah."}
            ],
        }
    )
    status, _ = edit_profile(USER, "I study Mishnah now", llm=llm)
    assert status == "applied"
    [event] = edit_logger.events
    assert event["input"]["request"] == "I study Mishnah now"
    assert "You study many books." in event["input"]["profile_before"]
    assert "You study Mishnah." in event["output"]["profile_after"]
    assert event["output"]["status"] == "applied" and event["output"]["model_reply"]
    assert event["metadata"]["user"] == tracing.user_hash(USER) != USER
    assert event["metadata"]["reason_code"] == "applied"


def test_a_never_store_refusal_keeps_only_its_codes(edit_logger):
    put_interests()
    llm = edit_model({"status": "applied", "sections": []})
    status, _ = edit_profile(USER, "note my mother's illness", llm=llm)
    assert status == "refused"
    [event] = edit_logger.events
    assert event["input"]["request"] is None
    assert event["output"]["reason"] is None and event["output"]["model_reply"] is None
    assert event["metadata"]["reason_code"] == "never_store"
    assert "illness" not in repr(event)


def test_a_tracing_failure_does_not_change_the_edit(monkeypatch):
    put_interests()
    monkeypatch.setattr(tracing, "get_edit_logger", lambda: RecordingLogger(fail=True))
    llm = edit_model({"status": "refused", "reason": "Not sure what to change."})
    assert edit_profile(USER, "make it better", llm=llm)[0] == "refused"


def test_a_never_store_refusal_by_the_model_check_keeps_only_its_codes(edit_logger):
    put_interests()
    llm = edit_model(
        {
            "status": "applied",
            "reason": "Done.",
            "sections": [
                {"key": "current_interests", "heading": "x", "body": "You study at night."}
            ],
        },
        check="yes",
    )
    assert edit_profile(USER, "I study at night", llm=llm)[0] == "refused"
    [event] = edit_logger.events
    assert event["metadata"]["reason_code"].startswith("never_store")
    assert event["input"] == {"request": None, "profile_before": None}
    assert event["output"]["profile_after"] is None and event["output"]["model_reply"] is None
    assert "night" not in repr(event)


def test_an_edit_that_ends_in_an_error_is_traced_without_text(edit_logger, monkeypatch):
    put_interests()

    def boom(*args, **kwargs):
        raise RuntimeError("database down")

    monkeypatch.setattr(profile_edit, "get_sections", boom)
    llm = edit_model({"status": "applied", "sections": []})
    with pytest.raises(RuntimeError):
        edit_profile(USER, "I study Mishnah now", llm=llm)
    [event] = edit_logger.events
    assert event["metadata"]["reason_code"] == "error:RuntimeError"
    assert "Mishnah" not in repr(event)


def test_tracing_errors_are_swallowed(monkeypatch):
    bt = RecordingLogger(fail=True)
    monkeypatch.setattr(tracing, "get_edit_logger", lambda: bt)
    tracing.log_edit("u1", {}, "rejected", None, "")
    assert bt.attempts == 1


def test_off_when_braintrust_logging_is_off(monkeypatch, settings):
    settings.BRAINTRUST_LOGGING_ENABLED = False
    monkeypatch.setenv(tracing.EDIT_PROJECT_ENV, "LA Profile Edits")
    assert tracing.get_edit_logger() is None
