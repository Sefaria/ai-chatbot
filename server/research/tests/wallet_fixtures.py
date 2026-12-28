"""
One example of each message between the page and the addresses of a wallet run, under
/api/v2/research/. test_wallet_api.py sends the requests and compares the answers, and the
page is built against them.

Every request is a POST that also carries "userId", the person's token, as all research
requests do. `clientId` is the browser tab's: made once, kept in sessionStorage.

The rule for which tab holds a turn: the first tab to call `turn` or `turn/alive` holds the
run. Each of its calls there and to `turn/answer` keeps it. Another tab gets 409
held_elsewhere until the holder was quiet for DEEP_RESEARCH_WALLET_QUIET_SECONDS (90). Only
the tab that took a turn may answer it, and only once. So a tab says it is alive every 10
seconds, while queued, while the model answers and while the worker works.

A tab gone for DEEP_RESEARCH_WALLET_PAGE_WAIT_SECONDS (300) ends the run with stopReason
"page_gone". The other two reasons of a wallet run are "wallet_limit" and "wallet_error".
"""

CLIENT_ID = "tab-7f3a9c2e"
TURN_ID = "22222222-2222-4222-8222-222222222222"
CONVERSATION = "c0ffee00c0ffee00c0ffee00c0ffee00"

# POST capability -> these keys are added for staff while the setting is "staff", and are not
# there for anyone else. `available`: a wallet worker is live.
CAPABILITY_EXTRA = {"wallet": {"available": True}}

# POST runs/<id>/start -> the run object (fixtures/contract/running_wallet.json has its keys:
# "provider", "account" and "relay"). "plan" and "plan_report" may be sent as before.
# `account` is the providerName the wallet's status gave; "Auto" is refused with 400.
# 404 research_unavailable: not staff or off. 429 busy: another wallet run is active.
START = {"provider": "wallet", "account": "Claude"}

# In the run object while a turn waits to be answered; else "relay": null
RELAY = {"turn": TURN_ID, "seq": 1}

# POST runs/<id>/turn. `have`: how many messages of `conversation` the page holds; 0 and ""
# at first and after a reload. The page then keeps messages[:from] + the new ones, and never
# adds the model's answer itself: the server sends it back with the next turn.
TAKE_TURN = {"clientId": CLIENT_ID, "conversation": "", "have": 0}

MESSAGES = [
    {"role": "system", "content": "You research a question in the library."},
    {"role": "user", "content": "How do the sources describe the evening Shema?"},
]
TOOLS = [
    {
        "name": "search",
        "description": "Search the library.",
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
    }
]
OPTIONS = {"maxTokens": 64000, "toolChoice": "auto"}

TURN = {
    "status": "running",
    "account": "Claude",
    "turn": {
        "id": TURN_ID,
        "seq": 1,
        "conversation": CONVERSATION,
        "from": 0,
        "messages": MESSAGES,
        "tools": TOOLS,
        "options": OPTIONS,
    },
}
# Nothing to answer now (queued, the worker works, stopping) or ever (ended): ask by `status`
NO_TURN = {"status": "queued", "account": "Claude", "turn": None}

# The messages of the turn after ANSWER below: the model's answer, then each tool's result. A
# failed tool's content begins "Error: ".
NEXT_MESSAGES = [
    {
        "role": "assistant",
        "content": "I will search.",
        "toolCalls": [{"id": "call_1", "name": "search", "arguments": {"query": "evening Shema"}}],
    },
    {"role": "tool", "toolCallId": "call_1", "name": "search", "content": "Mishnah Berakhot 1:1"},
]

# POST runs/<id>/turn/alive -> ALIVE. A `turn` other than the one being answered, or none,
# means: abort the call to the wallet.
PAGE_ALIVE = {"clientId": CLIENT_ID}
ALIVE = {"status": "running", "turn": TURN_ID}

# POST runs/<id>/turn/answer -> the run object. `provider` is what onStart named (else the
# status's providerName), `model` is the response's; `usage` is left out when there is none.
ANSWER = {
    "clientId": CLIENT_ID,
    "turn": TURN_ID,
    "response": {
        "message": NEXT_MESSAGES[0],
        "finishReason": "toolCalls",
        "model": "claude-sonnet-5-6",
        "provider": "Claude",
        "usage": {"inputTokens": 1200, "outputTokens": 40, "cachedInputTokens": 0},
    },
}
# Or the wallet's error. Not sent for wallet_locked: the page keeps the turn, asks for a click
# and calls the wallet again. site_busy: the page tries again three times, then sends it.
ANSWER_ERROR = {
    "clientId": CLIENT_ID,
    "turn": TURN_ID,
    "error": {"code": "site_daily_limit", "status": 429},
}

# Refusals of the three turn addresses, by HTTP status
ERRORS = {
    "not staff, or the setting is off": (404, {"error": "research_unavailable"}),
    "no such run, or another's": (404, {"error": "not_found"}),
    "another tab holds the run": (409, {"error": "held_elsewhere"}),
    "not a wallet run, or the turn is no longer waiting": (409, {"error": "wrong_state"}),
}
# A body that does not fit (too large, both response and error, ...) is 400 "Invalid request".
