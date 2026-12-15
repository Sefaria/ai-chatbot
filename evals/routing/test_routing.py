"""Unit tests for the cheap-route eval loaders. No model call, no network."""

import json
from pathlib import Path

import pytest

from routing import schema

HERE = Path(__file__).parent


def _router(**over):
    return {"id": "r1", "message": "thanks!", "route": "other", **over}


def _translation(**over):
    row = {
        "id": "t1",
        "query": "Translate Genesis 1:1 for me",
        "subtype": "ref_only",
        "expected_language": "en",
        "has_published_translation": True,
    }
    return {**row, **over}


def _write(path, rows):
    path.write_text("\n\n".join(json.dumps(r) for r in rows) + "\n")
    return path


def test_router_roundtrip_skips_blank_lines(tmp_path):
    p = _write(tmp_path / "r.jsonl", [_router(), _router(id="r2", route="discovery")])
    cases = schema.load_router_cases(p)
    assert [c.id for c in cases] == ["r1", "r2"] and cases[1].route == "discovery"
    assert cases[0].prior_assistant_turn is None and cases[0].example is False


@pytest.mark.parametrize(
    "bad",
    [{"route": "poetry"}, {"message": "  "}, {"id": ""}, {"example": "yes"}],
)
def test_router_rejects_bad_rows(bad):
    with pytest.raises(ValueError):
        schema.parse_router_case(_router(**bad))


def test_router_rejects_missing_field_and_duplicates(tmp_path):
    row = _router()
    del row["route"]
    with pytest.raises(ValueError, match="missing"):
        schema.parse_router_case(row)
    with pytest.raises(ValueError, match="duplicate"):
        schema.load_router_cases(_write(tmp_path / "d.jsonl", [_router(), _router()]))


def test_router_counts_and_target_gap(tmp_path):
    p = _write(tmp_path / "r.jsonl", [_router(), _router(id="r2", route="discovery")])
    cases = schema.load_router_cases(p)
    assert schema.route_counts(cases) == {"discovery": 1, "translation": 0, "other": 1}
    assert schema.router_target_gap(cases) == schema.ROUTER_TARGET - 2


def test_translation_roundtrip_and_scorer_input(tmp_path):
    p = _write(
        tmp_path / "t.jsonl",
        [_translation(page_url="https://www.sefaria.org/Genesis.1.1")],
    )
    (case,) = schema.load_translation_cases(p)
    assert case.scorer_input() == {
        "query": "Translate Genesis 1:1 for me",
        "page_url": "https://www.sefaria.org/Genesis.1.1",
        "summary": "",
    }


@pytest.mark.parametrize(
    "bad",
    [
        {"subtype": "poetry"},
        {"expected_language": "French"},
        {"expected_language": "EN"},
        {"expected_language": 5},
        {"has_published_translation": "yes"},
        {"query": ""},
    ],
)
def test_translation_rejects_bad_rows(bad):
    with pytest.raises(ValueError):
        schema.parse_translation_case(_translation(**bad))


def test_translation_rejects_duplicate_ids(tmp_path):
    with pytest.raises(ValueError, match="duplicate"):
        schema.load_translation_cases(
            _write(tmp_path / "t.jsonl", [_translation(), _translation()])
        )


def test_committed_example_files_load_and_are_marked_examples():
    router = schema.load_router_cases(HERE / "router_cases.example.jsonl")
    translation = schema.load_translation_cases(
        HERE / "translation_cases.example.jsonl"
    )
    assert 0 < len(router) <= 8 and 0 < len(translation) <= 8
    assert all(c.example for c in router + translation)


@pytest.mark.parametrize("code", ["en", "he", "es", "fr", "ru", "yid"])
def test_translation_accepts_any_language_code(code):
    assert (
        schema.parse_translation_case(
            _translation(expected_language=code)
        ).expected_language
        == code
    )


def test_spanish_example_expects_spanish():
    cases = schema.load_translation_cases(HERE / "translation_cases.example.jsonl")
    spanish = [c for c in cases if c.subtype == "other_language"]
    assert spanish and all(c.expected_language == "es" for c in spanish)
