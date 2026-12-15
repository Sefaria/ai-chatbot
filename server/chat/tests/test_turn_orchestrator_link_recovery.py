"""Link recovery in the orchestrator: fix only the failing link, never the apology."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from chat.V2.agent.contracts import AgentProgressUpdate
from chat.V2.agent.metrics_mapper import build_agent_response
from chat.V2.agent.progress import ProgressEmitter
from chat.V2.agent.response_link_validator import (
    LinkValidationIssue,
    LinkValidationResult,
    ResponseLinkValidator,
    extract_hrefs,
    strip_links,
    unlink_anchors,
)
from chat.V2.agent.turn_orchestrator import (
    ERROR_FALLBACK_MESSAGE,
    TurnOrchestrator,
)

BAD = "https://www.sefaria.org/Al_HaNissim_Invented.1"
GOOD = "https://www.sefaria.org/Genesis.1.1"


class StubValidator:
    """Rejects any href listed in `bad`, by looking at the text it is given."""

    def __init__(self, bad):
        self.bad = bad

    async def validate_response(self, text):
        issues = [
            LinkValidationIssue(href=h, reason="Invalid Sefaria text ref")
            for h in self.bad
            if h in text
        ]
        return LinkValidationResult(issues=issues)


def _orchestrator():
    return TurnOrchestrator(
        model="m",
        mcp_server_name="s",
        prompt_service=MagicMock(),
        create_mcp_server=MagicMock(),
        tool_runtime=MagicMock(),
        options_builder=MagicMock(),
        sdk_runner=MagicMock(),
        guardrail_gate=MagicMock(),
        router=MagicMock(),
        trace_logger=MagicMock(),
    )


async def _recover(draft, repairs, bad=(BAD,)):
    events: list[AgentProgressUpdate] = []
    instructions: list[str] = []
    queue = list(repairs)

    async def run_repair(instruction):
        instructions.append(instruction)
        return SimpleNamespace(final_text=queue.pop(0))

    output, result, status = await _orchestrator().recover_links(
        validator=StubValidator(bad),
        draft=draft,
        run_repair=run_repair,
        emitter=ProgressEmitter(events.append),
        raise_if_cancelled=lambda: None,
    )
    return output, result, status, events, instructions


@pytest.mark.asyncio
async def test_clean_draft_passes_without_events():
    draft = f"See [Genesis]({GOOD})."
    output, _, status, events, instructions = await _recover(draft, [])
    assert (output, status, events, instructions) == (draft, "pass", [], [])


@pytest.mark.asyncio
async def test_invalid_ref_is_repaired_and_the_repair_names_and_bans_it():
    draft = f"Read [Al HaNissim]({BAD}) and [Genesis]({GOOD})."
    fixed = f"Read Al HaNissim and [Genesis]({GOOD})."
    output, _, status, events, instructions = await _recover(draft, [fixed])
    assert status == "repaired"
    assert output == fixed
    assert BAD in instructions[0]
    assert "never use these again" in instructions[0]
    assert [(e.type, e.rejected_hrefs, e.stage) for e in events] == [
        ("validation_failed", [BAD], "repairing")
    ]


@pytest.mark.asyncio
async def test_failed_repair_strips_only_the_bad_link_never_the_apology():
    draft = f"Read [Al HaNissim]({BAD}) and [Genesis]({GOOD})."
    output, _, status, _, _ = await _recover(draft, [draft])
    assert status == "stripped"
    assert output == f"Read Al HaNissim and [Genesis]({GOOD})."
    assert output != ERROR_FALLBACK_MESSAGE


@pytest.mark.asyncio
async def test_empty_repair_keeps_the_draft_and_strips():
    draft = f'<p>See <a href="{BAD}">this</a>.</p>'
    output, _, status, _, _ = await _recover(draft, [""])
    assert status == "stripped"
    assert output == "<p>See this.</p>"


@pytest.mark.asyncio
async def test_no_draft_at_all_is_the_only_fallback():
    output, _, status, events, _ = await _recover("", [])
    assert (output, status, events) == (ERROR_FALLBACK_MESSAGE, "fallback", [])


def test_strip_links_leaves_good_links_and_images():
    text = f"[a]({BAD}) [b]({GOOD}) ![i]({BAD})"
    assert strip_links(text, [BAD]) == f"a [b]({GOOD}) ![i]({BAD})"


@pytest.mark.parametrize(
    "anchor",
    [
        '<a href="{u}">t</a>',
        "<a href='{u}'>t</a>",
        "<a href={u}>t</a>",
        "<a class=x href={u} title=y>t</a>",
        '<a href = "{u}" >t</a>',
        "<A HREF={u}>t</A>",
    ],
)
def test_strip_links_handles_every_anchor_form_extract_hrefs_reads(anchor):
    text = "See " + anchor.format(u=BAD) + " and " + anchor.format(u=GOOD)
    assert BAD in extract_hrefs(text)
    stripped = strip_links(text, [BAD])
    assert BAD not in extract_hrefs(stripped)
    assert GOOD in extract_hrefs(stripped)
    assert stripped.startswith("See t and ")


def test_strip_links_leaves_data_href_attributes_alone():
    text = f'<a data-href="{BAD}" href="{GOOD}">t</a>'
    assert strip_links(text, [BAD]) == text


def test_agent_response_carries_replaced_and_link_validation():
    usage = SimpleNamespace(
        input_tokens=0, output_tokens=0, cache_creation_tokens=0, cache_read_tokens=0
    )
    response = build_agent_response(
        content="x",
        tool_calls=[],
        latency_ms=1,
        model="m",
        trace_id="t",
        llm_call_count=1,
        usage=usage,
        total_cost_usd=None,
        replaced=True,
        link_validation="stripped",
    )
    assert response.replaced is True
    assert response.link_validation == "stripped"


# Anchors the regex in strip_links cannot read but the HTML parser (extract_hrefs) can.
PARSER_ONLY_ANCHORS = {
    "unclosed": f'<p>See <a href="{BAD}">this ref and more text</p>',
    "gt_in_attribute": f'<p>See <a title="a>b" href="{BAD}">this</a> ref.</p>',
    "nested_tags": f'<p>See <a href="{BAD}"><b>this</b> <i>ref</i></a> now.</p>',
}


def _real_validator(unreachable=()):
    client = AsyncMock()

    async def resolve(tref):
        if tref in unreachable:
            raise httpx.ConnectError("down")
        return {"is_ref": True, "url_ref": tref} if tref.startswith("Genesis") else None

    client.strict_resolve_ref.side_effect = resolve
    return ResponseLinkValidator(client)


async def _recover_with(validator, draft):
    async def run_repair(instruction):
        return SimpleNamespace(final_text=draft)

    return await _orchestrator().recover_links(
        validator=validator,
        draft=draft,
        run_repair=run_repair,
        emitter=ProgressEmitter(lambda event: None),
        raise_if_cancelled=lambda: None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("draft", PARSER_ONLY_ANCHORS.values(), ids=PARSER_ONLY_ANCHORS.keys())
async def test_anchor_the_regex_misses_is_still_unlinked_after_the_recheck(draft):
    output, _, status = await _recover_with(_real_validator(), draft)

    assert status == "stripped"
    assert BAD not in extract_hrefs(output)
    assert "<a" not in output
    assert "this" in output


def test_unclosed_bad_anchor_does_not_swallow_a_later_good_anchor():
    text = f'<p><a href="{BAD}">x and then <a href="{GOOD}">g</a> tail</p>'
    stripped = strip_links(text, [BAD])
    assert stripped == f'<p>x and then <a href="{GOOD}">g</a> tail</p>'
    assert extract_hrefs(stripped) == [GOOD]


@pytest.mark.asyncio
async def test_recheck_after_stripping_makes_no_second_network_lookup():
    draft = f'<p><a href="{BAD}">x</a> <a href="{GOOD}">g</a></p>'
    validator = _real_validator()

    await _recover_with(validator, draft)

    looked_up = [c.args[0] for c in validator.client.strict_resolve_ref.await_args_list]
    # the draft is validated once and the repaired text once; the stripped text is not
    assert looked_up.count("Genesis.1.1") == 2


def test_unlink_anchors_keeps_good_anchors_and_text():
    text = f'<a href="{GOOD}">g</a> <a title="x>y" href="{BAD}"><b>b</b></a>'
    assert unlink_anchors(text, [BAD]) == f'<a href="{GOOD}">g</a> <b>b</b>'
    assert unlink_anchors(text) == "g <b>b</b>"


def test_unlink_anchors_handles_multiline_text_and_nested_anchors():
    text = f'line one\n<a href="{BAD}">x\n<a href="{GOOD}">y</a></a>\nend'
    assert unlink_anchors(text, [BAD]) == f'line one\nx\n<a href="{GOOD}">y</a>\nend'


@pytest.mark.asyncio
async def test_unverified_link_never_ships_clickable_and_is_recorded():
    unverified = "https://www.sefaria.org/Genesis.2.2"
    draft = (
        f'<p>See <a href="{unverified}">Genesis 2:2</a> and <a href="{GOOD}">Genesis 1:1</a>.</p>'
    )

    output, result, status = await _recover_with(_real_validator({"Genesis.2.2"}), draft)

    assert status == "stripped"
    assert result.unverified == [unverified]
    assert output == f'<p>See Genesis 2:2 and <a href="{GOOD}">Genesis 1:1</a>.</p>'


@pytest.mark.asyncio
async def test_unverified_markdown_link_becomes_plain_text():
    unverified = "https://www.sefaria.org/Genesis.2.2"
    draft = f"See [Genesis 2:2]({unverified}) and [Genesis 1:1]({GOOD})."

    output, _, status = await _recover_with(_real_validator({"Genesis.2.2"}), draft)

    assert status == "stripped"
    assert output == f"See Genesis 2:2 and [Genesis 1:1]({GOOD})."
