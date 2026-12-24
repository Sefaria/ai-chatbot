"""The single-call Profile job end to end with a fake model. Made-up text only."""

import json
from datetime import timedelta

import pytest
from django.db import connection
from django.utils import timezone

from chat.models import PersonalizationSettings, ProfileWriterRun
from chat.V2.personalization import profile_store as store
from chat.V2.personalization import quota
from chat.V2.personalization.llm import FakeLLMClient
from chat.V2.personalization.profile_job import run_profile_job

from .run_rows import assert_run_rows_hold_no_user_text
from .test_profile_store import NOW, add_prompt, section

pytestmark = pytest.mark.django_db

USER = "upd-job-user"


def day(n):
    return NOW - timedelta(days=n)


def reply(*sections):
    return json.dumps({"sections": list(sections)})


def out(key, body, origin="inferred", support=(1,), heading=None):
    return {
        "key": key,
        "heading": heading or key or "x",
        "body": body,
        "origin": origin,
        "support": list(support),
    }


def model(*replies, check="no"):
    """A fake model: the update replies in order (the last repeats), a yes/no for the check."""
    queue = list(replies)

    def respond(system, user):
        if "yes or no" in system:
            return check
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return FakeLLMClient(respond)


def refusing(word, answer):
    """A fake model whose never-store check refuses any text holding `word`."""
    return FakeLLMClient(
        lambda system, user: ("yes" if word in user else "no") if "yes or no" in system else answer
    )


def update_calls(llm):
    return [c for c in llm.calls if "yes or no" not in c["system"]]


def seed():
    add_prompt(USER, "what does Rashi say on the first verse", at=day(3))
    add_prompt(USER, "answer in Hebrew please", at=day(2))
    add_prompt(USER, "and Ramban on the same verse", at=day(1))


def put(*sections):
    assert store.replace_sections(
        USER,
        store.get_settings(USER).profile_revision,
        list(sections),
        updated_by="la",
        processed_through=None,
        set_notice=False,
    )


def run(llm, **kw):
    return run_profile_job(USER, "run_now", now=NOW, llm=llm, **kw)


def stored():
    return {(s.key or s.heading): s for s in store.get_sections(USER)}


def good():
    return reply(
        out("reply_language", "You want answers in Hebrew.", "stated", [2]),
        out("commentators", "You look for Rashi and Ramban.", "inferred", [1, 3]),
    )


def test_first_run_applies_with_code_headings_and_support_dates():
    seed()
    result = run(model(good()))
    assert result.status == "applied" and result.reason is None
    rows = stored()
    assert rows["reply_language"].heading == "Reply language"
    assert rows["reply_language"].origin == "stated"
    assert rows["reply_language"].last_supported_at == day(2)
    assert rows["commentators"].last_supported_at == day(1)  # newest among prompts 1 and 3
    settings_ = store.get_settings(USER)
    assert (
        settings_.profile_revision == 1 and settings_.last_run_at > NOW
    )  # the job's own start, not `now`
    assert [s.key for s in store.get_sections(USER)] == ["reply_language", "commentators"]


def test_same_input_again_is_no_change_and_does_not_bump_the_revision():
    seed()
    llm = model(good())
    run(llm)
    again = run(llm)
    assert again.status == "no_change"
    assert store.get_settings(USER).profile_revision == 1
    assert ProfileWriterRun.objects.filter(user_id=USER, status="no_change").count() == 1


def test_an_invalid_reply_is_retried_once():
    seed()
    llm = model("not json", good())
    result = run(llm)
    assert (result.status, result.reason) == ("applied", "retry_succeeded")
    assert len(update_calls(llm)) == 2


def test_two_invalid_replies_keep_the_current_profile():
    seed()
    put(section("Reply language", "You want French.", key="reply_language", origin="stated"))
    llm = model("not json")
    result = run(llm)
    assert (result.status, result.reason) == ("failed", "validation_failed_kept_current")
    assert len(update_calls(llm)) == 2
    assert stored()["reply_language"].body == "You want French."
    row = ProfileWriterRun.objects.get(id=result.run_id)
    assert row.failed_check == "not_json_sections"
    assert store.get_settings(USER).last_run_at > NOW  # the job's own start, not `now`


def test_an_empty_valid_result_removes_non_user_sections_and_leaves_no_profile():
    seed()
    put(section("Reply language", "You want French.", key="reply_language", origin="stated"))
    result = run(model(reply()))
    assert (result.status, result.reason) == ("applied", "valid_empty")
    assert store.get_sections(USER) == []
    assert store.render_profile(store.get_sections(USER)) == ""


def test_an_empty_result_with_nothing_stored_is_a_no_change():
    seed()
    result = run(model(reply()))
    assert (result.status, result.reason) == ("no_change", "valid_empty")
    assert store.get_settings(USER).profile_revision == 0


def test_a_user_section_survives_an_output_that_omits_it():
    seed()
    mine = section("Reply language", "You asked for Yiddish.", key="reply_language", origin="user")
    mine.last_supported_at = day(40)
    put(mine, section("Commentators", "Old.", key="commentators", position=1))
    run(model(reply(out("answer_style", "You like short answers.", "stated", [3]))))
    row = stored()["reply_language"]
    assert (row.origin, row.body, row.last_supported_at) == ("user", mine.body, day(40))
    assert "commentators" not in stored()


def test_a_returned_user_section_keeps_its_date_and_an_inferred_claim_does_not_beat_it():
    seed()
    mine = section("Reply language", "You asked for Yiddish.", key="reply_language", origin="user")
    mine.last_supported_at = day(40)
    put(mine)
    run(model(reply(out("reply_language", "You write in English.", "inferred", [1, 2, 3]))))
    row = stored()["reply_language"]
    assert (row.origin, row.body, row.last_supported_at) == ("user", mine.body, day(40))


def test_a_later_outright_prompt_turns_a_user_section_stated():
    seed()
    put(section("Reply language", "You asked for Yiddish.", key="reply_language", origin="user"))
    result = run(model(reply(out("reply_language", "You want Hebrew.", "stated", [2]))))
    row = stored()["reply_language"]
    assert result.status == "applied"
    assert (row.origin, row.body, row.last_supported_at) == ("stated", "You want Hebrew.", day(2))


def test_a_never_store_section_is_dropped_alone():
    seed()
    result = run(
        model(
            reply(
                out("reply_language", "You want answers in Hebrew.", "stated", [2]),
                out(None, "You live in Tel Aviv.", "stated", [1], heading="Where you are"),
            )
        )
    )
    assert (result.status, result.reason) == ("applied", "never_store_rejected")
    assert list(stored()) == ["reply_language"]
    assert ProfileWriterRun.objects.get(id=result.run_id).failed_check == "never_store_terms"


@pytest.mark.parametrize("by_model", [True, False])
@pytest.mark.parametrize(
    "key,heading", [("current_interests", "Current interests"), (None, "Hebrew poems")]
)
def test_a_refused_change_keeps_the_stored_section(key, heading, by_model):
    seed()
    kind = "core" if key else "dynamic"
    put(section(heading, "You are exploring Rambam.", key=key, kind=kind))
    bad = "You ask about chess." if by_model else "You live in Tel Aviv."
    result = run(
        FakeLLMClient(
            lambda system, user: (
                ("yes" if bad in user else "no")
                if "yes or no" in system
                else reply(
                    out("reply_language", "You want answers in Hebrew.", "stated", [2]),
                    out(key, bad, heading=heading),
                )
            )
        )
    )
    assert (result.status, result.reason) == ("applied", "never_store_rejected")
    assert [s.body for s in store.get_sections(USER) if s.heading == heading] == [
        "You are exploring Rambam."
    ]
    assert "reply_language" in stored()


def test_only_a_refused_change_is_no_change():
    seed()
    put(section("Current interests", "You are exploring Rambam.", key="current_interests"))
    revision = store.get_settings(USER).profile_revision
    result = run(refusing("chess", reply(out("current_interests", "You ask about chess."))))
    assert (result.status, result.reason) == ("no_change", "never_store_rejected")
    assert stored()["current_interests"].body == "You are exploring Rambam."
    assert store.get_settings(USER).profile_revision == revision


@pytest.mark.parametrize("extra", ["", " You like Rashi."])
def test_refused_text_that_is_already_stored_is_removed(extra):
    seed()
    text = "You ask about chess."
    put(section("Current interests", text, key="current_interests"))
    result = run(refusing("chess", reply(out("current_interests", text + extra, "stated", [1]))))
    assert (result.status, result.reason) == ("applied", "never_store_rejected")
    assert stored() == {}


def test_a_stated_section_is_kept_before_an_inferred_one_when_both_do_not_fit(tune):
    tune(profile_max_words=50, profile_retry_words=40)
    seed()
    stated = "You are exploring " + ", ".join(["Rambam"] * 30) + "."
    put(
        section("Current interests", stated, key="current_interests", origin="stated"),
        section("Commentators you seek out", "You read Rashi often.", key="commentators"),
    )
    new = "You want answers in Hebrew with short English notes and many more words here."
    bad = [out("current_interests", "You ask about chess.", "stated", [1])]
    bad.append(out("commentators", "You ask about chess too."))
    result = run(refusing("chess", reply(out("reply_language", new, "stated", [2]), *bad)))
    assert result.reason == "never_store_rejected"
    assert list(stored()) == ["reply_language", "current_interests"]


def test_a_kept_section_stays_in_its_place():
    seed()
    put(
        section("Hebrew poems", "You read Bialik.", kind="dynamic"),
        section("Maps", "You like old maps.", kind="dynamic"),
    )
    revision = store.get_settings(USER).profile_revision
    result = run(
        model(
            reply(
                out(None, "You live in Tel Aviv.", heading="Hebrew poems"),
                out(None, "You like old maps.", heading="Maps"),
            )
        )
    )
    assert (result.status, result.reason) == ("no_change", "never_store_rejected")
    assert [s.heading for s in store.get_sections(USER)] == ["Hebrew poems", "Maps"]
    assert store.get_settings(USER).profile_revision == revision


def test_a_stored_section_that_fails_the_word_lists_is_not_kept():
    seed()
    put(section("Current interests", "You live in Haifa.", key="current_interests"))
    result = run(model(reply(out("current_interests", "You live in Tel Aviv."))))
    assert (result.status, result.reason) == ("applied", "never_store_rejected")
    assert stored() == {}


def test_a_stored_section_that_no_longer_fits_is_not_kept(tune):
    tune(profile_max_words=50, profile_retry_words=40)
    seed()
    long = (
        "You are exploring " + ", ".join(["Rambam"] * 42) + "."
    )  # fits alone, not with a new section
    put(section("Current interests", long, key="current_interests"))
    result = run(
        model(
            reply(
                out(
                    "reply_language",
                    "You want answers in Hebrew with short English notes.",
                    "stated",
                    [2],
                ),
                out("current_interests", "You live in Haifa."),
            )
        )
    )
    assert result.reason == "never_store_rejected"
    assert list(stored()) == ["reply_language"]


def test_instructions_are_sent_only_when_on_and_not_empty():
    seed()
    store.set_instructions(USER, "Keep it short.")
    llm = model(reply())
    run(llm)
    assert "<instructions>" in llm.calls[0]["user"]
    store.set_enabled(USER, "instructions", False)
    llm = model(reply())
    run(llm)
    assert "<instructions>" not in llm.calls[0]["user"]


def test_prompts_before_a_clear_are_not_read():
    seed()
    PersonalizationSettings.objects.update_or_create(
        user_id=USER, defaults={"cleared_at": day(1) - timedelta(hours=1)}
    )
    add_prompt(USER, "a question after the clear", at=NOW - timedelta(minutes=1))
    llm = model(reply())
    run(llm)
    user = llm.calls[0]["user"]
    assert "after the clear" in user and "Rashi" not in user


def test_prompts_older_than_60_days_reach_the_input():
    add_prompt(USER, "an old question about Rambam", at=day(100))
    llm = model(reply())
    run(llm)
    assert "an old question about Rambam" in llm.calls[0]["user"]


def test_no_prompts_makes_no_call_and_still_marks_the_run():
    llm = model(reply())
    result = run(llm)
    assert (result.status, result.reason) == ("no_change", "no_prompts") and llm.calls == []
    assert store.get_settings(USER).last_run_at > NOW  # the job's own start, not `now`


def test_a_model_error_fails_without_marking_the_run():
    seed()

    def boom(system, user):
        raise TimeoutError("slow")

    result = run(FakeLLMClient(boom))
    assert result.status == "failed" and result.reason == "error:TimeoutError"
    assert store.get_settings(USER).last_run_at is None


def test_a_held_lock_is_busy_and_over_quota_makes_no_call(tune):
    seed()
    lease = quota.acquire_job_lock(USER, timezone.now())
    assert run(model(reply())).status == "busy"
    quota.release_job_lock(USER, lease)
    tune(job_per_hour=0)
    llm = model(reply())
    assert run(llm).status == "quota" and llm.calls == []


def test_a_used_up_day_still_lets_the_nightly_run(tune):
    seed()
    tune(job_per_day=0)
    llm = model(reply())
    assert run(llm).status == "quota" and llm.calls == []
    result = run_profile_job(USER, "nightly", now=NOW, llm=model(reply()))
    assert result.status != "quota"


def test_the_nightly_pool_has_its_own_limit(tune):
    seed()
    tune(nightly_per_day=0)
    llm = model(reply())
    assert run_profile_job(USER, "nightly", now=NOW, llm=llm).status == "quota"
    assert llm.calls == []


def test_the_run_row_holds_counts_and_codes_only():
    seed()
    result = run(model(good()))
    row = ProfileWriterRun.objects.get(id=result.run_id)
    summary = json.loads(row.extraction)
    assert summary["prompts_read"] == 3
    assert summary["sections"] == [
        {"key": "reply_language", "origin": "stated", "support": 1},
        {"key": "commentators", "origin": "inferred", "support": 2},
    ]
    assert "Hebrew" not in row.extraction


def test_model_calls_happen_outside_a_transaction():
    seed()
    seen = []

    def respond(system, user):
        seen.append(bool(connection.savepoint_ids))  # the test's own atomic has none
        return "no" if "yes or no" in system else good()

    assert run(FakeLLMClient(respond)).status == "applied"
    assert len(seen) == 3 and not any(seen)  # the update call and one check per section


def test_a_run_finishing_after_a_clear_records_no_pre_clear_text():
    seed()
    put(section("Reply language", "You want French.", key="reply_language", origin="stated"))

    def respond(system, user):
        if "yes or no" in system:
            return "no"
        store.clear_profile(USER)  # the user clears while the job is in flight
        return good()

    result = run(FakeLLMClient(respond))
    row = ProfileWriterRun.objects.get(pk=result.run_id)
    assert (row.status, row.reason) == ("failed", "revision_moved")
    assert row.extraction == "" and row.profile_before == "" and row.profile_after == ""
    assert not store.get_sections(USER)


def test_a_job_that_loses_the_revision_race_to_an_edit_does_not_clobber_it():
    seed()
    put(section("Reply language", "You want French.", key="reply_language", origin="stated"))
    edited = section(
        "Reply language", "You asked for Yiddish.", key="reply_language", origin="user"
    )
    base = model(good())

    def respond(system, user):
        if "yes or no" not in system:  # a chat-to-edit lands while the job is working
            rev = store.get_settings(USER).profile_revision
            assert store.replace_sections(
                USER, rev, [edited], updated_by="you_la", processed_through=None, set_notice=False
            )
        return base.responder(system, user)

    result = run(FakeLLMClient(respond))
    assert (result.status, result.reason) == ("failed", "revision_moved")
    assert stored()["reply_language"].body == edited.body
    assert store.get_settings(USER).profile_updated_by == "you_la"
    assert store.get_settings(USER).last_run_at is None  # not a completed run: retried


def words(n, tag="word"):
    return " ".join([tag] * n)


def test_a_too_long_reply_gets_a_correction_and_then_applies():
    seed()
    long = reply(out("commentators", words(160), "inferred", [1, 3]))
    llm = model(long, good())
    result = run(llm)
    assert (result.status, result.reason) == ("applied", "retry_succeeded")
    calls = update_calls(llm)
    assert len(calls) == 2
    first, second = calls[0]["user"], calls[1]["user"]
    assert second.startswith(first)  # the same input, with the correction appended
    block = second[len(first) :]
    assert "<correction>" in block and "it had 160 words" in block
    assert "at most 120 words" in block and "Never drop a user section" in block
    assert "<previous_reply>" in block and "word word word" in block
    assert "<correction>" not in first


def test_both_too_long_trims_inferred_sections_and_keeps_stated_and_user():
    seed()
    put(section("Commentators", "You look for Rashi.", key="commentators", origin="user"))
    llm = model(
        reply(
            out("reply_language", words(60, "hebrew"), "stated", [2]),
            out(None, words(50, "pauses"), "inferred", [1], heading="Teaching habits"),
            out(None, words(60, "pace"), "inferred", [1, 3], heading="Pace"),
        )
    )
    result = run(llm)
    assert (result.status, result.reason) == ("applied", "trimmed_to_fit")
    assert len(update_calls(llm)) == 2
    rows = {s.heading: s for s in store.get_sections(USER)}
    assert set(rows) == {"Reply language", "Commentators", "Pace"}
    assert rows["Reply language"].origin == "stated"
    assert rows["Commentators"].origin == "user"
    assert sum(len(s.body.split()) for s in store.get_sections(USER)) < 150
    row = ProfileWriterRun.objects.get(id=result.run_id)
    assert row.reason == "trimmed_to_fit" and row.status == "applied"


def test_a_stored_user_section_can_push_the_saved_profile_over_and_inferred_is_trimmed():
    seed()
    put(section("Commentators", words(100, "rashi"), key="commentators", origin="user"))
    llm = model(
        reply(
            out("reply_language", words(30, "hebrew"), "stated", [2]),
            out(None, words(30, "pace"), "inferred", [1, 3], heading="Pace"),
        )
    )
    result = run(llm)
    assert (result.status, result.reason) == ("applied", "trimmed_to_fit")
    assert [s.key for s in store.get_sections(USER)] == ["reply_language", "commentators"]
    assert store.get_sections(USER)[1].origin == "user"
    assert len(update_calls(llm)) == 1


def test_the_least_supported_inferred_core_section_goes_first():
    seed()
    llm = model(
        reply(
            out("reply_language", words(70, "hebrew"), "inferred", [1]),
            out("commentators", words(70, "rashi"), "inferred", [1, 2, 3]),
            out(None, words(20, "pace"), "stated", [2], heading="Pace"),
        )
    )
    result = run(llm)
    assert (result.status, result.reason) == ("applied", "trimmed_to_fit")
    assert [s.key or s.heading for s in store.get_sections(USER)] == ["commentators", "Pace"]


def test_only_stated_and_user_and_too_long_keeps_the_current_profile():
    seed()
    put(section("Commentators", words(60, "rashi"), key="commentators", origin="user"))
    llm = model(reply(out("reply_language", words(100, "hebrew"), "stated", [2])))
    result = run(llm)
    assert (result.status, result.reason) == ("failed", "validation_failed_kept_current")
    assert len(update_calls(llm)) == 1  # a valid reply that cannot fit is not asked again
    assert store.get_settings(USER).profile_revision == 1
    assert stored()["commentators"].body == words(60, "rashi")
    row = ProfileWriterRun.objects.get(id=result.run_id)
    assert (
        row.failed_check == "too_long" and store.get_settings(USER).last_run_at > NOW
    )  # the job's own start, not `now`


def test_a_not_json_reply_gets_the_return_only_json_correction():
    seed()
    llm = model("sorry, here is my answer: not json", good())
    result = run(llm)
    assert (result.status, result.reason) == ("applied", "retry_succeeded")
    block = update_calls(llm)[1]["user"]
    assert "not a JSON object with a sections list" in block
    assert "Return only the JSON object, nothing else." in block
    assert "sorry, here is my answer" in block


def test_no_user_text_reaches_the_run_row_on_the_retry_paths():
    add_prompt(USER, "ZEBRA-PRIVATE-7 asks about the Ramban", at=day(3))
    add_prompt(USER, "answer in Hebrew please", at=day(2))
    add_prompt(USER, "and Ramban on the same verse", at=day(1))
    put(section("Commentators", "You look for Rashi.", key="commentators", origin="user"))
    llm = model(
        reply(
            out("reply_language", words(60, "hebrew"), "stated", [2]),
            out(None, words(60, "QUOKKA-PRIVATE-9"), "inferred", [1], heading="Quokka notes"),
            out(None, words(60, "pace"), "inferred", [1, 3], heading="Pace"),
        )
    )
    result = run(llm)
    assert result.reason == "trimmed_to_fit"
    assert_run_rows_hold_no_user_text(USER, ["ZEBRA-PRIVATE-7", "QUOKKA-PRIVATE-9", "Quokka"])


def test_trimming_never_drops_an_inferred_echo_of_a_stored_stated_section():
    seed()
    put(section("Reply language", words(60, "stored"), key="reply_language", origin="stated"))
    llm = model(
        reply(
            out("reply_language", words(60, "fresh"), "inferred", [1]),
            out("commentators", words(60, "rashi"), "inferred", [1, 2, 3]),
            out(None, words(40, "pace"), "stated", [2], heading="Pace"),
        )
    )
    result = run(llm)
    assert (result.status, result.reason) == ("applied", "trimmed_to_fit")
    rows = stored()
    assert rows["reply_language"].origin == "stated"
    assert rows["reply_language"].body == words(60, "stored")
    assert "commentators" not in rows and "Pace" in rows


def test_a_trim_that_would_empty_the_reply_fails_and_keeps_the_stored_profile():
    seed()
    put(section("Commentators", words(60, "rashi"), key="commentators", origin="user"))
    llm = model(reply(out("reply_language", words(100, "hebrew"), "inferred", [1])))
    result = run(llm)
    assert (result.status, result.reason) == ("failed", "validation_failed_kept_current")
    assert len(update_calls(llm)) == 1
    assert stored()["commentators"].body == words(60, "rashi")
    assert "reply_language" not in stored()
    assert store.get_settings(USER).profile_revision == 1
    assert ProfileWriterRun.objects.get(id=result.run_id).failed_check == "too_long"


def test_a_job_given_an_old_now_still_holds_a_fresh_lock():
    """The nightly passes its start time as `now`; hours later a per-message job must still see
    the nightly job's lock as held, so the two never run for one user at once."""
    seed()
    hours_ago = timezone.now() - timedelta(hours=3)
    seen = {}

    def respond(system, user):
        if "yes or no" not in system and "lease" not in seen:
            seen["lease"] = quota.acquire_job_lock(USER, timezone.now())
        return "no" if "yes or no" in system else good()

    run_profile_job(USER, "nightly", now=hours_ago, llm=FakeLLMClient(respond))
    assert seen["lease"] is None  # the concurrent job found the lock held, not stale
    row = ProfileWriterRun.objects.get(user_id=USER)
    assert row.started_at > hours_ago


def test_a_run_refused_by_the_quota_leaves_an_over_limit_row_and_no_call(tune):
    seed()
    tune(job_per_day=0)
    llm = model(reply())
    result = run(llm)
    assert result.status == "quota" and llm.calls == []
    row = ProfileWriterRun.objects.get(user_id=USER)
    assert result.run_id == row.id
    assert row.status == "over_limit" and row.reason == "over_limit"
    assert row.cost_usd is None and row.model == ""
    assert store.get_settings(USER).last_run_at is None  # still due for the next run
