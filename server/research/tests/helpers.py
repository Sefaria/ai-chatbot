"""Shared builders for the research tests. All ids are made up."""

from decimal import Decimal

from chat.tests.test_streaming_integration import create_test_token
from research.models import ResearchRun

SECRET = "test-secret-key-for-tokens"
# A token carries the stored id and the Sefaria user id (both invented).
STAFF_ID = "1001"
OTHER_ID = "2002"


def token(sefaria_id=STAFF_ID, **kwargs) -> str:
    return create_test_token(
        f"user-{sefaria_id}", SECRET, payload_override={"user_id": int(sefaria_id)}, **kwargs
    )


def make_run(user=STAFF_ID, **fields) -> ResearchRun:
    number = ResearchRun.objects.count() + 1
    values = {
        "user_id": f"user-{user}",
        "session_id": f"sess_{number}",
        "message_id": f"msg_{number}",
        "question_message_id": fields.get("message_id", f"msg_{number}"),
        "question": "How do the sources describe the evening Shema?",
        "language": "en",
        "limit_seconds": 480,
        "limit_tool_calls": 40,
        "limit_cost_usd": Decimal("2"),
        **fields,
    }
    return ResearchRun.objects.create(**values)
