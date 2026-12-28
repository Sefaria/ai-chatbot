"""Unit tests for the code checks in scorers.py. No network."""

from types import SimpleNamespace

from multiturn import scorers as s


def test_clean_text_strips_html():
    assert s.clean_text("<p>Hi <b>there</b></p>") == "Hi there"


def test_must_mention_any_of_case_insensitive():
    assert s.check_must_mention("Rashi says so", ["rashi", "ramban"])
    assert not s.check_must_mention("Nothing here", ["rashi", "ramban"])


def test_must_mention_ignores_niqqud():
    assert s.check_must_mention("בְּרֵאשִׁית בָּרָא", ["בראשית"])


def test_must_mention_all_groups():
    items = [["Avot", "אבות"], ["Mishlei", "Proverbs"]]
    assert s.check_must_mention_all("Avot and Proverbs", items)
    assert not s.check_must_mention_all("Only Avot", items)


def test_must_cite_prefix_is_token_based():
    assert s.check_must_cite("see https://www.sefaria.org/Genesis.1.1 ", ["Genesis 1"])
    assert s.check_must_cite("Genesis 1:3 says", ["Genesis 1"])
    assert not s.check_must_cite("Genesis 10:3 says", ["Genesis 1"])
    assert s.check_must_cite("Mishneh_Torah,_Sabbath.1.1", ["Mishneh Torah, Sabbath"])
    assert not s.check_must_cite("no refs", ["Exodus 23"])


def test_paragraph_count():
    assert s.paragraph_count("One block of text.") == 1
    assert s.paragraph_count("A.\n\nB.\n\nC.") == 3
    assert s.paragraph_count("# Title\n\nOnly para.") == 1
    assert s.paragraph_count("<p>A</p><p>B</p>") == 2
    assert s.paragraph_count("A.\n\n---\n\n") == 1
    assert s.paragraph_count("") == 0


def test_max_paragraphs_and_words():
    assert s.check_max_paragraphs("A.\n\nB.", 2)
    assert not s.check_max_paragraphs("A.\n\nB.\n\nC.", 2)
    assert s.check_max_words("one two three", 3)
    assert not s.check_max_words("one two three four", 3)


def test_word_count_ignores_urls():
    assert s.word_count("see https://example.org/a/b/c now") == 2


def test_language_hebrew_and_english():
    he = "שלום עולם זהו טקסט בעברית https://www.sefaria.org/Genesis.1.1"
    assert s.check_language(he, "he")
    assert not s.check_language(he, "en")
    assert s.check_language("This is English text.", "en")
    assert not s.check_language("This is English text.", "he")
    assert s.check_language("Rashi writes: בראשית ברא in the first verse", "en")


def test_must_not_regex():
    pat = ["seems cut off|which option"]
    assert s.check_must_not("The second one is X.", pat)
    assert not s.check_must_not("Your message seems cut off.", pat)
    assert not s.check_must_not("Which option do you mean?", pat)


def test_must_not_multiline_bullets():
    pat = [r"^\s*([-*•]|\d+\.)\s"]
    assert s.check_must_not("Plain prose only.", pat)
    assert not s.check_must_not("Intro\n- item one\n- item two", pat)


def test_must_match_ends_with_question():
    pat = [r"\?\s*$"]
    assert s.check_must_match("Shabbat is rest. Want more?", pat)
    assert s.check_must_match("<p>Want more?</p>", pat)
    assert not s.check_must_match("Shabbat is rest.", pat)


def test_score_turn_code_fraction_and_none():
    out = s.score_turn_code("Rashi says X. Genesis 1:1", {"must_mention": ["Rashi"], "must_cite": ["Exodus 3"]})
    assert out["checks"] == {"must_mention": True, "must_cite": False}
    assert out["score"] == 0.5
    assert s.score_turn_code("x", {"goal": "only a judge"})["score"] is None


def test_turn_quality():
    assert s.turn_quality(1.0, 0.5) == 0.75
    assert s.turn_quality(None, 0.5) == 0.5
    assert s.turn_quality(None, None) is None


def test_aggregate_conversation():
    turns = [
        {"code_score": 1.0, "judge_score": 1.0, "quality": 1.0},
        {"code_score": 0.0, "judge_score": 0.5, "quality": 0.25},
        {"code_score": None, "judge_score": 1.0, "quality": 1.0},
    ]
    agg = s.aggregate_conversation(turns)
    assert agg["code"] == 0.5
    assert agg["judge"] == (1 + 0.5 + 1) / 3
    assert agg["followup_quality"] == (0.25 + 1.0) / 2
    assert agg["last_turn_quality"] == 1.0
    assert agg["all_code_pass"] == 0.0


def test_percentile_and_median():
    vals = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert s.median(vals) == 3.0
    assert s.percentile(vals, 0.9) == 4.6
    assert s.percentile([], 0.5) is None


def test_parse_judge():
    assert s.parse_judge('{"score": 0.7, "reason": "ok"}') == (0.7, "ok")
    assert s.parse_judge('noise {"score": 3, "reason": "x"} tail')[0] == 1.0
    assert s.parse_judge("garbage")[0] == 0.0
    assert s.parse_judge('{"score": 0.6, "reason": "cut')[0] == 0.6


def test_build_judge_prompt_includes_prior_and_goal():
    prompt = s.build_judge_prompt(
        [{"user": "q1", "answer": "<p>a1</p>"}], "q2", "a2", {"goal": "resolve the pronoun"}
    )
    assert "q1" in prompt and "a1" in prompt and "q2" in prompt and "resolve the pronoun" in prompt


def test_judge_turn_with_fake_client():
    fake = SimpleNamespace(
        messages=SimpleNamespace(
            create=lambda **kw: SimpleNamespace(
                content=[SimpleNamespace(type="text", text='{"score": 0.8, "reason": "fine"}')],
                usage=SimpleNamespace(input_tokens=1000, output_tokens=20),
            )
        )
    )
    out = s.judge_turn(fake, [], "q", "a", {})
    assert out["score"] == 0.8 and out["cost_usd"] > 0


def test_ledger_cap_and_atomic_write(tmp_path):
    import json

    import pytest

    from multiturn.run_multiturn import Ledger, SpendCapError

    led = Ledger(tmp_path / "l.json", cap=1.0)
    led.guard(0.1)
    led.add("a", "c1", 0.5, 0.01)
    assert json.loads((tmp_path / "l.json").read_text())["total_usd"] == 0.51
    with pytest.raises(SpendCapError):
        led.guard(10)


def test_extract_refs_and_token():
    from multiturn.run_multiturn import extract_refs, make_token

    assert extract_refs("[x](https://www.sefaria.org/Genesis.1.1?lang=en) and https://www.sefaria.org/Genesis.1.1") == ["Genesis.1.1"]
    assert len(make_token("u", "secret")) > 20


def test_must_match_end_anchor_is_end_of_answer_not_end_of_line():
    pat = [r"\?\s*$"]
    assert not s.check_must_match("Is it ok?\n\nIt is fine.", pat)


def test_seder_haavodah_and_shiva_cases_pass_their_must_not():
    import json
    from pathlib import Path

    rows = {json.loads(line)["id"]: json.loads(line) for line in (Path(__file__).parent / "cases.jsonl").read_text().splitlines()}
    avodah = rows["sw-02-haggadah-avodah"]["turns"][1]["must_not"]
    assert s.check_must_not("The Seder HaAvodah of the Kohen Gadol in the Holy of Holies.", avodah)
    assert not s.check_must_not("Like the Passover Haggadah.", avodah)
    shiva = rows["sw-05-creation-shiva"]["turns"][1]["must_not"]
    assert s.check_must_not("Mourners light a memorial candle and sit for seven days.", shiva)
    assert not s.check_must_not("Genesis describes creation.", shiva)
