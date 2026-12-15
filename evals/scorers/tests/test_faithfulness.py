"""Fixed-trace tests for the faithfulness scorer (R20s). No network, no model calls.

Run from the repo root:
    python -m pytest evals/scorers/tests/test_faithfulness.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "code_scorers"))
import faithfulness  # noqa: E402
from faithfulness import handler  # noqa: E402

GEN_1_1 = "בְּרֵאשִׁית בָּרָא אֱלֹהִים אֵת הַשָּׁמַיִם וְאֵת הָאָרֶץ"
RASHI = "Rashi on Genesis 1:1: the Torah begins with Bereshit to teach that Israel is called reshit."


def _answer(quote: str, ref: str = "Genesis 1:1") -> str:
    return (
        f'<p>See <a class="response-link" href="https://www.sefaria.org/{ref.replace(" ", "_")}">'
        f'{ref}</a>: <span class="response-quote">{quote}</span></p>'
    )


def _run(output, tool_results, **meta):
    # All claims judged supported unless a test says otherwise, so a pass is a real 1.0.
    meta.setdefault("judge_verdicts", [{"id": 0, "verdict": "supported"}])
    return handler(None, output, None, {"tool_results": tool_results, **meta})


def test_no_tool_results_is_not_relevant():
    r = _run(_answer(GEN_1_1), [])
    assert r["score"] is None


def test_no_tool_results_says_not_wired():
    r = _run(_answer(GEN_1_1), [])
    assert r["metadata"]["reason"].startswith("not wired")
    assert r["metadata"]["wired"] is False
    assert "not wired" not in _run("Hello there", [{"content": GEN_1_1}])["metadata"]["reason"]


def test_no_claims_is_not_relevant():
    r = _run("Hello, how can I help?", [{"content": GEN_1_1}])
    assert r["score"] is None


def test_quote_found_in_tool_result_passes():
    r = _run(
        _answer(GEN_1_1),
        [{"name": "get_text", "ref": "Genesis 1:1", "content": GEN_1_1}],
    )
    assert r["score"] == 1.0
    assert r["metadata"]["unmatched_quotes"] == []


def test_quote_matches_ignoring_nikud_and_html():
    plain = "בראשית ברא אלהים את השמים ואת הארץ"
    r = _run(_answer(plain), [{"ref": "Genesis 1:1", "content": f"<b>{GEN_1_1}</b>"}])
    assert r["score"] == 1.0


def test_ellipsis_fragments_each_match():
    q = "בראשית ברא אלהים... ואת הארץ"
    assert (
        _run(_answer(q), [{"ref": "Genesis 1:1", "content": GEN_1_1}])["score"] == 1.0
    )


def test_invented_quote_fails():
    r = _run(_answer("בראשית ברא אלהים מטוס ולא ידע איש"), [{"content": GEN_1_1}])
    assert r["score"] == 0.0
    assert len(r["metadata"]["unmatched_quotes"]) == 1


def test_english_quote_matches_case_insensitively():
    r = _run(
        _answer("the Torah begins with Bereshit", "Rashi on Genesis 1:1"),
        [{"ref": "Rashi on Genesis 1:1", "content": RASHI}],
    )
    assert r["score"] == 1.0


def test_cited_ref_never_retrieved_fails():
    out = (
        '<a class="response-link" href="https://www.sefaria.org/Exodus.3.14">Exodus 3:14</a>'
        " says something."
    )
    r = _run(out, [{"content": GEN_1_1, "ref": "Genesis 1:1"}])
    assert r["score"] == 0.0
    assert r["metadata"]["unretrieved_refs"] == ["Exodus.3.14"]


def test_cited_ref_retrieved_via_ref_field_passes():
    out = '<a class="response-link" href="https://www.sefaria.org/Genesis.1.1">Genesis 1:1</a> opens the Torah.'
    r = _run(out, [{"content": GEN_1_1, "ref": "Genesis 1:1"}])
    assert r["score"] == 1.0


def test_tool_results_read_from_trace_events():
    trace = [
        {"type": "tool_use", "name": "get_text"},
        {
            "type": "tool_result",
            "input": {"ref": "Genesis 1:1"},
            "content": [{"type": "text", "text": GEN_1_1}],
        },
    ]
    r = handler(
        None,
        _answer(GEN_1_1),
        None,
        {"trace": trace, "judge_verdicts": [{"id": 0, "verdict": "supported"}]},
    )
    assert r["score"] == 1.0


def test_judge_items_are_prepared_but_not_run():
    r = _run(
        _answer(GEN_1_1),
        [{"ref": "Genesis 1:1", "content": GEN_1_1}],
        judge_verdicts=[],
    )
    items = r["metadata"]["judge_items"]
    assert items and items[0]["claim"] and items[0]["evidence"]
    assert r["metadata"]["judge"] == "pending"


def test_judge_contradiction_fails_when_verdicts_supplied():
    r = _run(
        _answer(GEN_1_1),
        [{"content": GEN_1_1}],
        judge_verdicts=[{"id": 0, "verdict": "contradicted"}],
    )
    assert r["score"] == 0.0
    assert r["metadata"]["judge"] == "done"


def test_judge_supported_verdict_passes():
    r = _run(
        _answer(GEN_1_1),
        [{"ref": "Genesis 1:1", "content": GEN_1_1}],
        judge_verdicts=[{"id": 0, "verdict": "supported"}],
    )
    assert r["score"] == 1.0


def test_unjudged_pass_is_not_a_one():
    r = _run(
        _answer(GEN_1_1),
        [{"ref": "Genesis 1:1", "content": GEN_1_1}],
        judge_verdicts=[],
    )
    assert r["score"] is None
    assert r["metadata"]["judge"] == "pending"
    assert r["metadata"]["deterministic_passed"] is True


def test_unjudged_deterministic_failure_is_still_zero():
    r = _run(
        _answer("בראשית ברא אלהים מטוס ולא ידע איש"),
        [{"ref": "Genesis 1:1", "content": GEN_1_1}],
        judge_verdicts=[],
    )
    assert r["score"] == 0.0


def test_missing_verdict_is_not_judged():
    out = _answer(GEN_1_1) + "<p>" + _answer(GEN_1_1) + "</p>"
    r = _run(
        out,
        [{"ref": "Genesis 1:1", "content": GEN_1_1}],
        judge_verdicts=[{"id": 0, "verdict": "supported"}],
    )
    assert r["score"] is None
    assert r["metadata"]["judge"] == "incomplete"
    assert r["metadata"]["judge_missing_ids"]


def test_unknown_id_and_malformed_verdicts_are_not_passing():
    for bad in (
        [{"id": 99, "verdict": "supported"}],
        [{"id": 0, "verdict": "great"}],
        [{"id": 0}],
        ["supported"],
    ):
        r = _run(
            _answer(GEN_1_1),
            [{"ref": "Genesis 1:1", "content": GEN_1_1}],
            judge_verdicts=bad,
        )
        assert r["score"] is None
        assert r["metadata"]["judge"] == "incomplete"
        assert r["metadata"]["judge_malformed"] == 1
        assert r["metadata"]["judge_missing_ids"] == [0]


def test_get_text_versions_list_is_searched():
    payload = {
        "ref": "Genesis 1:1",
        "versions": [
            {"language": "he", "text": GEN_1_1},
            {"language": "en", "text": "In the beginning God created"},
        ],
    }
    r = _run(_answer(GEN_1_1), [{"ref": "Genesis 1:1", "content": payload}])
    assert r["score"] == 1.0


def test_json_string_tool_result_with_escaped_hebrew_is_decoded():
    import json

    escaped = json.dumps(
        {"versions": [{"language": "he", "text": GEN_1_1}]}, ensure_ascii=True
    )
    assert "\\u05" in escaped
    r = _run(_answer(GEN_1_1), [{"ref": "Genesis 1:1", "content": escaped}])
    assert r["score"] == 1.0


def test_judge_prompt_has_placeholders():
    assert "{claim}" in faithfulness.JUDGE_PROMPT
    assert "{evidence}" in faithfulness.JUDGE_PROMPT


def _link(ref_href: str, quote: str = "") -> str:
    q = f' <span class="response-quote">{quote}</span>' if quote else ""
    return f'<p><a class="response-link" href="https://www.sefaria.org/{ref_href}">x</a>{q}</p>'


def test_mixed_hebrew_english_corpus_matches_capitalised_english_quote():
    payload = {"versions": [{"text": GEN_1_1}, {"text": "The Torah begins with Bereshit to teach"}]}
    r = _run(
        _answer("The Torah begins with Bereshit"),
        [{"ref": "Genesis 1:1", "content": payload}],
    )
    assert r["score"] == 1.0
    assert r["metadata"]["unmatched_quotes"] == []


def test_range_citation_matches_retrieved_verse_inside_it():
    r = _run(_link("Genesis.1.1-3"), [{"ref": "Genesis 1:1", "content": GEN_1_1}])
    assert r["metadata"]["unretrieved_refs"] == []
    assert r["score"] == 1.0


def test_cited_verse_inside_retrieved_range_is_retrieved():
    r = _run(_link("Genesis.1.2"), [{"ref": "Genesis 1:1-3", "content": GEN_1_1}])
    assert r["metadata"]["unretrieved_refs"] == []


def test_verse_outside_retrieved_range_is_not_retrieved():
    r = _run(_link("Genesis.1.4"), [{"ref": "Genesis 1:1-3", "content": GEN_1_1}])
    assert r["metadata"]["unretrieved_refs"] == ["Genesis.1.4"]
    r = _run(_link("Genesis.1.1"), [{"ref": "Genesis 1:10", "content": GEN_1_1}])
    assert r["metadata"]["unretrieved_refs"] == ["Genesis.1.1"]


def test_ref_matcher_is_token_based_and_shared():
    m = faithfulness._ref_matches
    assert m("genesis 1", "genesis 1 1")
    assert m("genesis 1 1", "genesis 1")
    assert not m("genesis 1 1", "genesis 1 10")
    assert not m("genesis 1 1", "genesis 10")
    assert m("genesis 1 1-2 3", "genesis 1 20")
    assert not m("berakhot 2a", "berakhot 2b")


def test_evidence_does_not_take_verses_that_merely_share_a_prefix():
    claim = {"claim": "x", "refs": ["Genesis.1.1"]}
    results = [
        {"ref": "Genesis 1:10", "text": "ten text"},
        {"ref": "Genesis 1:1", "text": "one text"},
    ]
    assert faithfulness._evidence_for(claim, results) == "one text"


def test_duplicate_verdict_id_is_malformed_and_keeps_the_contradiction():
    r = _run(
        _answer(GEN_1_1),
        [{"ref": "Genesis 1:1", "content": GEN_1_1}],
        judge_verdicts=[{"id": 0, "verdict": "contradicted"}, {"id": 0, "verdict": "supported"}],
    )
    assert r["metadata"]["judge"] == "incomplete"
    assert r["metadata"]["judge_malformed"] == 1
    assert r["score"] == 0.0


def test_boolean_verdict_ids_are_malformed():
    r = _run(
        _answer(GEN_1_1),
        [{"ref": "Genesis 1:1", "content": GEN_1_1}],
        judge_verdicts=[{"id": False, "verdict": "supported"}],
    )
    assert r["metadata"]["judge_malformed"] == 1
    assert r["score"] is None


def test_evidence_fallback_ranks_results_that_mention_the_claim_first():
    claim = {"claim": "Rashi says Israel is called reshit", "refs": []}
    results = [
        {"ref": "", "text": "search hit unrelated " * 300},
        {"ref": "", "text": RASHI},
    ]
    assert "Israel is called reshit" in faithfulness._evidence_for(claim, results)


def test_long_matched_result_is_windowed_around_the_claim_words():
    claim = {"claim": "Israel is called reshit", "refs": ["Genesis.1.1"]}
    results = [{"ref": "Genesis 1:1", "text": ("filler " * 1000) + RASHI}]
    assert "Israel is called reshit" in faithfulness._evidence_for(claim, results)


def test_ref_named_only_in_a_listing_is_not_retrieved():
    listing = "Related: Exodus 3:14, Genesis 1:1"
    r = _run(_link("Exodus.3.14"), [{"name": "search", "content": listing}])
    assert r["metadata"]["unretrieved_refs"] == ["Exodus.3.14"]
    assert r["score"] == 0.0


def test_ref_inside_a_get_text_payload_counts_as_retrieved():
    r = _run(_link("Genesis.1.1"), [{"content": {"ref": "Genesis 1:1", "versions": [{"text": GEN_1_1}]}}])
    assert r["metadata"]["unretrieved_refs"] == []


def test_link_with_href_before_class_is_checked():
    out = '<p><a href="https://www.sefaria.org/Exodus.3.14" class="response-link">x</a></p>'
    r = _run(out, [{"ref": "Genesis 1:1", "content": GEN_1_1}])
    assert r["metadata"]["unretrieved_refs"] == ["Exodus.3.14"]
    assert r["score"] == 0.0


def test_quote_span_with_class_after_other_attribute_is_checked():
    out = '<p><span data-x="1" class="response-quote">בראשית ברא אלהים מטוס ולא ידע איש</span></p>'
    r = _run(out, [{"ref": "Genesis 1:1", "content": GEN_1_1}])
    assert len(r["metadata"]["unmatched_quotes"]) == 1


def test_dict_output_without_text_gives_no_claims():
    r = _run({"content": "", "meta": "<a class='response-link' href='https://www.sefaria.org/X.1'>x</a>"}, [{"content": GEN_1_1}])
    assert r["score"] is None


def test_search_result_text_snippet_is_searched():
    result = {"name": "search", "content": {"results": [{"ref": "Genesis 1:1", "text_snippet": GEN_1_1}]}}
    # the quote is found; the ref was only listed by a search, so it stays unretrieved by design
    assert _run(_answer(GEN_1_1), [result])["metadata"]["unmatched_quotes"] == []


def test_english_translations_payload_is_searched_and_ref_read_from_reference():
    quote = "In the beginning God created heaven and earth"
    payload = {
        "reference": "Genesis 1:1",
        "englishTranslations": [{"versionTitle": "JPS", "text": quote}],
    }
    r = _run(_answer(quote), [{"name": "get_english_translations", "content": payload}])
    assert r["score"] == 1.0
    assert r["metadata"]["unretrieved_refs"] == []


def test_unknown_key_with_text_is_searched():
    r = _run(_answer(GEN_1_1), [{"ref": "Genesis 1:1", "content": {"exact": GEN_1_1}}])
    assert r["score"] == 1.0


def test_tool_input_is_not_a_source():
    r = _run(
        _answer("a quote the model invented itself"),
        [{"ref": "Genesis 1:1", "input": {"query": "a quote the model invented itself"}, "content": GEN_1_1}],
    )
    assert r["score"] == 0.0


def test_ref_read_from_input_reference():
    r = _run(_answer(GEN_1_1), [{"name": "get_text", "input": {"reference": "Genesis 1:1"}, "content": GEN_1_1}])
    assert r["score"] == 1.0
    assert r["metadata"]["unretrieved_refs"] == []


def test_ref_read_from_payload_reference():
    r = _run(_answer(GEN_1_1), [{"content": {"reference": "Genesis 1:1", "text": GEN_1_1}}])
    assert r["metadata"]["unretrieved_refs"] == []


def test_html_entities_and_nbsp_are_normalised():
    r = _run(
        _answer("Moses said &quot;let my people go&quot; to Pharaoh"),
        [{"ref": "Genesis 1:1", "content": "Moses said \"let&nbsp;my people\u00a0go\" to  Pharaoh"}],
    )
    assert r["score"] == 1.0


def test_maqaf_joined_words_match_a_spaced_quote():
    verse = "בְּרֵאשִׁ֖ית בָּרָ֣א אֱלֹהִ֑ים אֵ֥ת־הַשָּׁמַ֖יִם"
    r = _run(_answer("ברא אלהים את השמים"), [{"ref": "Genesis 1:1", "content": verse}])
    assert r["score"] == 1.0
