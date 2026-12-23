"""The texts the model is given, and what happens to a run that is refused, stops early or
grows long."""

from decimal import Decimal

import pytest
from asgiref.sync import async_to_sync
from claude_agent_sdk import ResultError, ResultMessage
from claude_agent_sdk.types import StreamEvent

from chat.V2.pricing import compute_cost
from research import history, report, search
from research.agent import ResearchAgent
from research.backends import base
from research.backends.base import Passage, Segment, Version, render
from research.budget import Budget
from research.loop import claude_sdk
from research.loop.base import Limits, Resume
from research.loop.claude_sdk import ClaudeSDKLoop
from research.loop.refusal import ApiResult
from research.loop.scripted import ScriptedLoop
from research.models import ResearchRun
from research.planner import _schema, _task
from research.tests.helpers import make_run
from research.tests.test_sources import Words, call
from research.tests.test_trail import Library
from research.tests.worker_fixtures import RESEARCH, library, queued, reload, submit
from research.worker import Worker

pytestmark = pytest.mark.django_db

OPUS, SONNET = "claude-opus-5-6", "claude-sonnet-5-6"
CLAIM = {"kind": "claim", "text": "The verse says so.", "refs": ["Genesis 1:1"]}
REPORT = {"title": "T", "short_answer": [CLAIM], "findings": [{"heading": "H", "items": [CLAIM]}]}
REVIEW = {"tool": "review", "input": {"lines": [], "not_looked_for": []}}


@pytest.fixture(autouse=True)
def review_is_required(monkeypatch):
    monkeypatch.setattr(ResearchAgent, "review_required", True)


def agent_for(backend=None, **fields):
    run = make_run(**{"status": "running", **fields})
    return ResearchAgent(run, backend or Library(), None, Budget(run))


def tools(agent):
    return {t.name: t for t in agent.tools()}


# --- Tool texts ---


@pytest.mark.parametrize(
    "tool, said",
    [
        ("find", "up to 30 places"),
        ("find", "A list that comes back full may have left places out"),
        ("browse", "see how a book is built"),
        ("read", "a whole chapter, daf or section at once"),
        ("resolve", "or close names when it does not"),
        ("note", "what the sources say and not open questions"),
        ("review", "State conclusions, not how you reached them"),
        ("submit_report", "after review"),
    ],
)
def test_the_tools_say(tool, said):
    assert said in tools(agent_for())[tool].description


def test_every_input_of_every_tool_is_described():
    def check(schema, path):
        for name, value in schema.get("properties", {}).items():
            if "const" not in value and "enum" not in value:
                assert value.get("description"), f"{path}.{name}"
            check(value, f"{path}.{name}")
        for inner in [schema.get("items"), *schema.get("oneOf", [])]:
            if inner:
                check(inner, path)

    for name, tool in tools(agent_for()).items():
        check(tool.schema, name)
    check(_schema(may_ask=True), "submit_plan")


def test_the_review_asks_what_was_not_looked_for():
    schema = tools(agent_for())["review"].schema

    assert schema["required"] == ["lines", "not_looked_for"]
    assert "objections" in schema["properties"]


# --- What code says ---


def test_the_task_puts_the_persons_words_in_tags():
    agent = agent_for(plan=["When"], clarification="Which?", answer="The early ones")

    task = agent._task()

    assert task.startswith("<question>\n") and "</question>" in task
    assert (
        "<clarification>\nYou asked: Which?\nTheir answer: The early ones\n</clarification>" in task
    )
    assert "<report_outline>" not in task and "<earlier_work>" not in task
    assert task.endswith("Research it and hand in the report.")


def test_an_interrupted_run_is_told_there_is_still_room():
    agent = agent_for(plan=["When"])
    call(agent, "read", ref="Genesis 1:1")

    task = agent._task()

    assert "<earlier_work>" in task and "there is still ample room" in task
    assert "Genesis 1:1" in task and "within what is left" not in task


def test_the_planner_task_is_tagged_too():
    run = make_run(clarification="Which?")

    text = _task(run)

    assert text.startswith(f"<question>\n{run.question}\n</question>")
    assert "Their answer: (they skipped the question)\n</clarification>\n\nDo not ask" in text


def test_the_review_lists_what_was_dropped_and_never_opened(sefaria_tools):
    words = [base.Hit("Exodus 2:2", "a"), base.Hit("Ruth 1:1", "b"), base.Hit("Ruth 2:3", "c")]
    agent = agent_for(Library(words), plan=["a"], search_sources=["words"])
    call(agent, "find", query="q")
    call(agent, "find", query="q again")
    call(agent, "read", ref="Exodus 2:2")
    call(agent, "read", ref="Genesis 1:1")
    note = {"heading": "H", "items": [CLAIM]}
    call(agent, "note", **note)

    reply = call(agent, "review", lines=[], not_looked_for=[])

    assert "Opened, and in none of your notes: Exodus 2:2.\n" in reply.text
    assert "never opened, by how often they came up: Ruth (4)." in reply.text
    assert "These are facts to judge by, not targets." in reply.text


def test_a_review_with_nothing_to_list_leaves_those_lines_out():
    text = call(agent_for(plan=["a"]), "review", lines=[], not_looked_for=[]).text

    assert "none of your notes" not in text and "never opened" not in text
    assert "no plan_line" not in text


def test_a_report_of_the_wrong_shape_has_three_tries():
    agent = agent_for(plan=["a"])
    call(agent, "review", lines=[], not_looked_for=[])

    first = call(agent, "submit_report", title="x")
    second = call(agent, "submit_report", title="x")
    third = call(agent, "submit_report", title="x")

    assert first.text.endswith("Fix it and submit again.")
    assert second.text.endswith("Fix only that and submit again.")
    assert third.is_error and "submit again" not in third.text


def test_a_wrong_shape_before_the_review_is_named_not_held():
    reply = call(agent_for(plan=["a"]), "submit_report", title="x")

    assert reply.text.startswith("Not accepted:")


def test_notes_have_room_for_a_long_research():
    agent = agent_for()
    agent.run.notes = [{}] * 199
    note = {"heading": "H", "items": [CLAIM]}

    assert call(agent, "note", **note).text == "Saved."
    full = call(agent, "note", **note)

    assert full.text == "No room for more notes. Those you have are kept; go on without new ones."


class Failing(Words):
    def __init__(self, error):
        super().__init__()
        self.error = error

    async def read(self, ref):
        raise self.error


@pytest.mark.parametrize(
    "error, said",
    [
        (base.NotFound("x"), "This does not show that the library lacks it"),
        (RuntimeError("x"), "Try it once more, or another way."),
    ],
)
def test_a_failed_read_says_what_to_do(error, said):
    assert said in call(agent_for(Failing(error)), "read", ref="Genesis 1:1").text


def test_an_invalid_input_names_the_field():
    reply = call(agent_for(), "read", ref="")

    assert reply.text == "Invalid input: ref must be a text and may not be empty."


@pytest.mark.parametrize("total, of", [(9, "2 of 9 segments"), (0, "2 segments")])
def test_a_cut_passage_says_where(total, of):
    segments = [Segment("Genesis 1:1", "a"), Segment("Genesis 1:2", "b")]
    passage = Passage("Genesis 1", "x", [Version("", "he", "rtl", segments)], total, cut=True)

    assert f"it is shown up to Genesis 1:2, {of}. To see the rest" in render(passage)


def test_nothing_found_says_to_try_other_words():
    said = "Nothing found in these words. Other words or spellings may find it."

    assert said in search.render_found([], [])
    assert said in render([])


def test_the_word_search_is_asked_for_more(sefaria_tools):
    asked = []

    class Counting(Words):
        async def find(self, query, *, book="", limit=10):
            asked.append(limit)
            return []

    call(agent_for(Counting(), search_sources=["words"]), "find", query="q")

    assert asked == [25]


def test_the_limits_of_a_long_research():
    assert (report.MAX_SECTIONS, report.MAX_ITEMS, report.MAX_REFS) == (60, 120, 60)
    assert (search.MAX_FOUND, search.MAX_SNIPPET_CHARS, search.MAX_TOPIC_REFS) == (30, 300, 30)
    assert claude_sdk.SUMMARY_TOKENS == 16_000
    assert history.REPORT_CONTEXT_CHARS == 40_000


def test_the_plan_shows_the_usual_time_not_the_safety_limit(settings):
    from research.limits import minutes_range

    settings.DEEP_RESEARCH_USUAL_MINUTES = (10, 40)

    assert minutes_range(5400) == [10, 40]
    assert minutes_range(480) == [8, 8]


@pytest.mark.parametrize(
    "model, per_million",
    [
        ("claude-opus-5-5", (4, 20, 5, 0.2)),
        ("claude-opus-5", (5, 25, 6.25, 0.5)),
        ("claude-opus-4-8", (5, 25, 6.25, 0.5)),
        ("claude-sonnet-5-5", (2, 10, 2.5, 0.1)),
        ("claude-sonnet-5", (2, 10, 2.5, 0.2)),
    ],
)
def test_a_model_the_cli_may_fall_back_to_has_a_price(model, per_million):
    costs = [compute_cost(model, *[1_000_000 if i == n else 0 for i in range(4)]) for n in range(4)]

    assert costs == pytest.approx(list(per_million))


# --- Going on after an early end ---

END = {"end_turn": True}


def run_research(steps, **fields):
    run = queued(**fields)
    loop = ScriptedLoop({"plan": [], "research": steps}, SONNET)
    Worker(loop, library).run_once()
    return reload(run), loop


def test_a_model_that_ends_early_is_told_to_go_on():
    run, loop = run_research([END, *RESEARCH[:-1], REVIEW, submit()])

    assert run.status == "done"
    assert len(loop.continued) == 1
    assert loop.continued[0].startswith("The report has not been handed in")


def test_it_is_told_twice_at_most():
    run, loop = run_research([*RESEARCH[:2], END, END, END, submit()])

    assert len(loop.continued) == 2
    assert run.status == "partial"


@pytest.mark.parametrize(
    "steps",
    [
        [*RESEARCH[:-1], REVIEW, submit(), END],
        [*RESEARCH[:-1], REVIEW, submit(quote="not in the passage"), END],
    ],
    ids=["accepted", "in repair"],
)
def test_it_is_not_told_after_a_report(steps):
    _, loop = run_research(steps)

    assert loop.continued == []


class Client:
    """One SDK session: each query is answered by the next result."""

    def __init__(self, results):
        self.results, self.queries = list(results), []

    def __call__(self, options):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def query(self, prompt):
        self.queries.append(prompt)

    async def receive_response(self):
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        yield result


def result(cost=None, stop_reason=None, **fields):
    values = {
        "subtype": "success",
        "duration_ms": 1,
        "duration_api_ms": 1,
        "is_error": False,
        "num_turns": 1,
        "session_id": "s",
        "total_cost_usd": cost,
        "stop_reason": stop_reason,
    }
    return ResultMessage(**{**values, **fields})


def sdk(client, texts=()):
    said = iter([*texts])
    loop = ClaudeSDKLoop(SONNET, client_cls=client)

    async def usage(*args):
        pass

    async def again():
        return "new"

    resume = Resume(lambda: next(said, None), again)
    limits = Limits(5, Decimal("1"))
    return async_to_sync(loop.run)("S", "task", [], limits, lambda: False, usage, resume)


@pytest.mark.parametrize("costs", [(0.2, 0.5), (0.5, 0.2)])
def test_the_sdk_loop_goes_on_in_one_session_and_counts_its_cost_once(costs):
    client = Client([result(costs[0]), result(costs[1])])

    done = sdk(client, ["go on"])

    assert client.queries == ["task", "go on"]
    assert (done.ended, done.cost_usd) == ("end_turn", 0.5)


# --- Refusals ---


def test_the_sdk_loop_says_a_refusal_and_does_not_go_on():
    client = Client([result(stop_reason="refusal")])

    done = sdk(client, ["go on"])

    assert done.ended == "refused" and client.queries == ["task"]


def test_a_refusal_raised_by_the_sdk_is_one_too():
    error = ResultError("x", data={"stop_reason": "refusal"})

    assert sdk(Client([error])).ended == "refused"


class Refusing(ScriptedLoop):
    """Refuses the models named, after it has done some work."""

    def __init__(self, refuses, model=OPUS):
        research = [*RESEARCH[:-1], REVIEW, submit()]
        super().__init__({"plan": [], "research": research}, model)
        self.refuses, self.tasks = refuses, []

    async def run(self, system, prompt, *args):
        self.tasks.append((self.model, prompt))
        if self.model not in self.refuses:
            return await super().run(system, prompt, *args)
        for step in RESEARCH[:3]:  # it searched, read and noted before the refusal
            tool = next(t for t in args[0] if t.name == step["tool"])
            await tool.run(step["input"])
        return ApiResult("", "refused")


@pytest.mark.parametrize("model, other", [(OPUS, SONNET), (SONNET, OPUS)])
def test_a_refused_run_starts_again_on_the_other_model_with_a_new_task(model, other):
    loop = Refusing({model}, model=model)
    run = queued(model=model)

    Worker(loop, library).run_once()

    run = reload(run)
    assert [m for m, _ in loop.tasks] == [model, other]
    assert "<earlier_work>" not in loop.tasks[0][1]
    assert "Berakhot 2a" in loop.tasks[1][1] and "A noted finding." in loop.tasks[1][1]
    assert (run.status, run.model, run.model_fallback_from) == ("done", other, model)


def test_refused_twice_ends_with_what_the_notes_hold():
    loop = Refusing({OPUS, SONNET})
    run = queued(model=OPUS)

    Worker(loop, library).run_once()

    run = reload(run)
    assert [m for m, _ in loop.tasks] == [OPUS, SONNET]
    assert run.status == "partial" and run.report["findings"]
    assert ResearchRun.objects.get(pk=run.pk).report["partial"] is True


# --- The day's money ---


def test_two_runs_go_at_once_until_most_of_the_days_money_is_spent():
    from django.conf import settings as real

    from research import limits

    assert real.DEEP_RESEARCH_SITE_COST_PER_DAY_USD == 90
    a_run = real.DEEP_RESEARCH_MAX_COST_USD
    make_run(status="running", limit_cost_usd=a_run)  # its whole limit is held for it
    spent = make_run(status="done", cost_usd=Decimal("66"))

    limits.check_capacity(a_run)
    ResearchRun.objects.filter(pk=spent.pk).update(cost_usd=Decimal("66.01"))

    with pytest.raises(limits.LimitReached):
        limits.check_capacity(a_run)


def test_a_refusal_over_its_reasoning_is_not_tried_on_another_model(monkeypatch):
    logged = []
    monkeypatch.setattr(claude_sdk.logger, "log", lambda level, said, *args: logged.append(args))
    delta = {"stop_details": {"category": "reasoning_extraction"}}
    stream = StreamEvent(
        uuid="u", session_id="s", event={"type": "content_block_delta", "delta": delta}
    )

    class Streaming(Client):
        async def receive_response(self):
            yield stream
            yield result(stop_reason="refusal")

    done = sdk(Streaming([]))

    assert done.ended == "error"
    assert logged == [("reasoning_extraction",)]
