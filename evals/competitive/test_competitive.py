"""Unit tests for the competitive benchmark. Stubs only: no network, no model call."""

import asyncio
import json

import pytest

from competitive import adapters, domains, judge, schema


def _row(**over):
    row = {
        "id": "q1",
        "question": "Who was Rashi?",
        "persona": "beginner",
        "beginner": True,
        "rubric": ["names classical commentators"],
    }
    return {**row, **over}


def test_load_dataset_roundtrip(tmp_path):
    p = tmp_path / "d.jsonl"
    p.write_text(json.dumps(_row()) + "\n\n" + json.dumps(_row(id="q2")) + "\n")
    qs = schema.load_dataset(p)
    assert [q.id for q in qs] == ["q1", "q2"] and qs[0].rubric == (
        "names classical commentators",
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"persona": "tourist"},
        {"rubric": []},
        {"beginner": "yes"},
        {"question": "  "},
        {"rubric": "cites_rashi"},
        {"rubric": ["ok", 3]},
        {"question": 5},
        {"id": 7},
    ],
)
def test_schema_rejects_bad_rows(bad):
    with pytest.raises(ValueError):
        schema.parse_question(_row(**bad))


def test_schema_rejects_missing_field_and_duplicate_ids(tmp_path):
    row = _row()
    del row["rubric"]
    with pytest.raises(ValueError):
        schema.parse_question(row)
    p = tmp_path / "d.jsonl"
    p.write_text(json.dumps(_row()) + "\n" + json.dumps(_row()) + "\n")
    with pytest.raises(ValueError):
        schema.load_dataset(p)


def test_example_dataset_loads():
    from pathlib import Path

    assert len(schema.load_dataset(Path(__file__).parent / "cases.example.jsonl")) == 2


@pytest.mark.parametrize(
    "url,cat",
    [
        ("https://www.sefaria.org/Genesis.1.1", "sefaria"),
        ("https://chabad.org/x", "jewish"),
        ("https://en.wikipedia.org/wiki/Rashi", "wikipedia"),
        ("https://www.jstor.org/stable/1", "academic"),
        ("https://www.biblegateway.com/passage", "christian"),
        ("https://notsefaria.org/x", "other"),
        ("https://sefaria.org.evil.com/x", "other"),
        ("not a url", "other"),
    ],
)
def test_classify_domain(url, cat):
    assert domains.classify_domain(url) == cat


def test_domain_mix_counts_distinct_urls_and_strips_punctuation():
    text = "See [Gen](https://www.sefaria.org/Genesis.1.1), https://www.sefaria.org/Genesis.1.1 and https://en.wikipedia.org/wiki/Rashi."
    mix = domains.domain_mix(text)
    assert mix["sefaria"] == 1 and mix["wikipedia"] == 1 and mix["christian"] == 0
    assert set(mix) == set(domains.CATEGORIES)


def test_la_adapter_uses_injected_send():
    async def send(session_id, text):
        assert text == "hi" and session_id.startswith("bench-")
        return {"answer": "ans", "latency_s": 1.5, "cost_usd": 0.02}

    a = asyncio.run(adapters.LAAdapter(send).answer("q1", "hi"))
    assert (a.product, a.text, a.latency_s, a.cost_usd) == ("la", "ans", 1.5, 0.02)


def test_claude_adapter_uses_injected_complete():
    async def complete(model, question):
        return f"{model}:{question}"

    a = asyncio.run(adapters.ClaudeAdapter(complete).answer("q1", "hi"))
    assert (
        a.product == "claude"
        and a.text == f"{adapters.CLAUDE_BENCHMARK_MODEL}:hi"
        and a.latency_s >= 0
    )


@pytest.mark.parametrize("cls", [adapters.GeminiAdapter, adapters.ChatGPTAdapter])
def test_other_vendor_adapters_raise(cls):
    with pytest.raises(NotImplementedError):
        asyncio.run(cls().answer("q1", "hi"))


def _answers():
    return [
        adapters.Answer("la", "q1", "Sefaria says X", 1.0),
        adapters.Answer("claude", "q1", "As Claude, I think Y", 2.0),
        adapters.Answer("gemini", "q1", "Google Gemini: Z", 3.0),
    ]


def test_blind_hides_product_names_and_order_is_seeded():
    q = schema.parse_question(_row())
    items, key = judge.blind(q, _answers(), seed=1)
    blob = " ".join(i.text + i.label for i in items).lower()
    assert not any(n in blob for n in ("sefaria", "claude", "gemini", "google", "la"))
    assert set(key.values()) == {"la", "claude", "gemini"}
    assert items == judge.blind(q, _answers(), seed=1)[0]
    assert [i.label for i in items] == ["answer-1", "answer-2", "answer-3"]


def test_judge_question_maps_verdicts_back_to_products():
    q = schema.parse_question(_row(rubric=["a", "b"]))

    def stub(item):
        assert not hasattr(item, "product")
        return judge.Verdict((True, "Y" in item.text))

    out = judge.judge_question(q, _answers(), stub, seed=3)
    assert out["claude"].score == 1.0 and out["la"].score == 0.5


def test_judge_question_rejects_wrong_verdict_length():
    q = schema.parse_question(_row(rubric=["a", "b"]))
    with pytest.raises(ValueError):
        judge.judge_question(q, _answers(), lambda item: judge.Verdict((True,)))


def test_scrub_keeps_urls_but_hides_names_in_prose():
    from .judge import REDACTED, scrub

    text = "Sefaria says see https://www.sefaria.org/Genesis.1.1?lang=bi and [x](https://www.sefaria.org/Rashi), thanks Claude."
    out = scrub(text)
    assert "https://www.sefaria.org/Genesis.1.1?lang=bi" in out
    assert "(https://www.sefaria.org/Rashi)" in out
    assert out.startswith(f"{REDACTED} says")
    assert out.endswith(f"thanks {REDACTED}.")
