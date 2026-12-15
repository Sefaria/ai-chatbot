"""Integration tests for the V2 streaming chat endpoint.

These tests ensure backwards compatibility when refactoring the authentication
and session management code.
"""

import asyncio
import base64
import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from chat.models import ChatMessage, ChatSession
from chat.V2.agent import AgentProgressUpdate, AgentResponse, TurnCancelled
from chat.V2.views import _compute_turn_count


@pytest.fixture(autouse=True)
def mock_auxiliary_services():
    """Endpoint tests exercise persistence and transport without external LLM calls."""
    executors = []

    def executor_factory():
        executor = ThreadPoolExecutor(max_workers=1)
        executors.append(executor)
        return executor

    with (
        patch("chat.V2.views._create_traced_executor", side_effect=executor_factory),
        patch("chat.V2.views._flush_braintrust"),
        patch("chat.V2.views.get_summary_service") as summary,
        patch("chat.V2.appetizer.appetizer_service.get_appetizer_service") as appetizer,
    ):
        summary.return_value.update_summary.return_value.to_prompt_text.return_value = (
            "test summary"
        )
        appetizer.return_value.find_appetizer = AsyncMock(return_value=None)
        yield
        for executor in executors:
            executor.shutdown(wait=True)


def create_test_token(
    user_id: str, secret: str, expires_at=None, payload_override: dict | None = None
) -> str:
    """Create a valid encrypted token for testing."""
    if expires_at is None:
        expires_at = timezone.now() + timedelta(hours=1)

    payload = {"id": user_id, "expiration": expires_at.isoformat()}
    if payload_override:
        payload.update(payload_override)
    payload_bytes = json.dumps(payload).encode("utf-8")

    key = hashlib.sha256(secret.encode("utf-8")).digest()
    aesgcm = AESGCM(key)
    nonce = b"\x00" * 12
    encrypted = aesgcm.encrypt(nonce, payload_bytes, None)

    token_bytes = nonce + encrypted
    return base64.urlsafe_b64encode(token_bytes).decode("ascii").rstrip("=")


@pytest.mark.django_db
class TestStreamingEndpointAuthentication:
    """Tests for authentication in the streaming endpoint."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @pytest.fixture
    def valid_request_data(self, secret):
        return {
            "userId": create_test_token("user_123", secret),
            "sessionId": "sess_test123",
            "messageId": "msg_test123",
            "timestamp": timezone.now().isoformat(),
            "text": "Hello, Claude!",
        }

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_valid_token_authenticates_successfully(
        self, mock_get_agent, client, valid_request_data
    ):
        """Valid user token should authenticate and process request."""
        mock_agent = MagicMock()
        mock_agent.send_message = AsyncMock(
            return_value=AgentResponse(
                content="Hello! How can I help?",
                tool_calls=[],
                latency_ms=100,
                trace_id="trace_123",
            )
        )
        mock_get_agent.return_value = mock_agent

        response = client.post(
            "/api/v2/chat/stream",
            data=valid_request_data,
            format="json",
        )

        # Streaming endpoint returns 200 for SSE
        assert response.status_code == 200
        assert response["Content-Type"] == "text/event-stream"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_expired_token_returns_401(self, client, secret):
        """Expired token should return 401 Unauthorized."""
        expired_time = timezone.now() - timedelta(hours=1)
        request_data = {
            "userId": create_test_token("user_123", secret, expires_at=expired_time),
            "sessionId": "sess_test123",
            "messageId": "msg_test123",
            "timestamp": timezone.now().isoformat(),
            "text": "Hello",
        }

        response = client.post(
            "/api/v2/chat/stream",
            data=request_data,
            format="json",
        )

        assert response.status_code == 401
        assert response.data["error"] == "userId_expired"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_invalid_token_returns_401(self, client):
        """Invalid/corrupted token should return 401 Unauthorized."""
        request_data = {
            "userId": "invalid-token-not-encrypted",
            "sessionId": "sess_test123",
            "messageId": "msg_test123",
            "timestamp": timezone.now().isoformat(),
            "text": "Hello",
        }

        response = client.post(
            "/api/v2/chat/stream",
            data=request_data,
            format="json",
        )

        assert response.status_code == 401
        assert response.data["error"] == "invalid_userId"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="wrong-secret")
    def test_token_with_wrong_secret_returns_401(self, client, secret):
        """Token encrypted with different secret should return 401."""
        request_data = {
            "userId": create_test_token("user_123", secret),  # Uses different secret
            "sessionId": "sess_test123",
            "messageId": "msg_test123",
            "timestamp": timezone.now().isoformat(),
            "text": "Hello",
        }

        response = client.post(
            "/api/v2/chat/stream",
            data=request_data,
            format="json",
        )

        assert response.status_code == 401
        assert response.data["error"] == "invalid_userId"

    def test_missing_token_returns_400(self, client):
        """Missing userId should return 400 Bad Request."""
        request_data = {
            "sessionId": "sess_test123",
            "messageId": "msg_test123",
            "timestamp": timezone.now().isoformat(),
            "text": "Hello",
        }

        response = client.post(
            "/api/v2/chat/stream",
            data=request_data,
            format="json",
        )

        assert response.status_code == 400

    @override_settings(CHATBOT_USER_TOKEN_SECRET="")
    def test_missing_server_secret_returns_401(self, client, secret):
        """Missing server secret should return 401 since auth cannot proceed."""
        request_data = {
            "userId": create_test_token("user_123", secret),
            "sessionId": "sess_test123",
            "messageId": "msg_test123",
            "timestamp": timezone.now().isoformat(),
            "text": "Hello",
        }

        response = client.post(
            "/api/v2/chat/stream",
            data=request_data,
            format="json",
        )

        assert response.status_code == 401
        assert response.data["error"] == "invalid_userId"


@pytest.mark.django_db
class TestStreamingEndpointSessionManagement:
    """Tests for session creation and management."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @pytest.fixture
    def mock_agent(self):
        mock = MagicMock()
        mock.send_message = AsyncMock(
            return_value=AgentResponse(
                content="Hello! How can I help?",
                tool_calls=[],
                latency_ms=100,
                trace_id="trace_123",
            )
        )
        return mock

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_session_created_on_first_message(self, mock_get_agent, client, secret, mock_agent):
        """First message should create a new session."""
        mock_get_agent.return_value = mock_agent

        session_id = "sess_new_session"
        request_data = {
            "userId": create_test_token("user_456", secret),
            "sessionId": session_id,
            "messageId": "msg_first",
            "timestamp": timezone.now().isoformat(),
            "text": "First message",
        }

        # Verify session doesn't exist
        assert not ChatSession.objects.filter(session_id=session_id).exists()

        response = client.post("/api/v2/chat/stream", data=request_data, format="json")
        assert response.status_code == 200

        # Verify session was created
        session = ChatSession.objects.get(session_id=session_id)
        assert session.user_id == "user_456"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_session_reused_on_subsequent_messages(
        self, mock_get_agent, client, secret, mock_agent
    ):
        """Subsequent messages should reuse existing session."""
        mock_get_agent.return_value = mock_agent

        session_id = "sess_existing"
        user_id = "user_789"

        # Create initial session
        ChatSession.objects.create(session_id=session_id, user_id=user_id)

        request_data = {
            "userId": create_test_token(user_id, secret),
            "sessionId": session_id,
            "messageId": "msg_second",
            "timestamp": timezone.now().isoformat(),
            "text": "Second message",
        }

        response = client.post("/api/v2/chat/stream", data=request_data, format="json")
        assert response.status_code == 200

        # Verify only one session exists
        assert ChatSession.objects.filter(session_id=session_id).count() == 1


@pytest.mark.django_db
class TestStreamingEndpointMessagePersistence:
    """Tests for message persistence to database."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @pytest.fixture
    def mock_agent(self):
        mock = MagicMock()
        mock.send_message = AsyncMock(
            return_value=AgentResponse(
                content="This is the assistant response.",
                tool_calls=[{"tool_name": "get_text", "tool_input": {"reference": "Genesis 1:1"}}],
                latency_ms=150,
                trace_id="trace_persist",
            )
        )
        return mock

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_user_message_persisted_to_db(self, mock_get_agent, client, secret, mock_agent):
        """User message should be saved to ChatMessage table."""
        mock_get_agent.return_value = mock_agent

        user_id = "user_persist"
        session_id = "sess_persist"
        message_id = "msg_user_persist"
        message_text = "What is the meaning of Genesis 1:1?"

        request_data = {
            "userId": create_test_token(user_id, secret),
            "sessionId": session_id,
            "messageId": message_id,
            "timestamp": timezone.now().isoformat(),
            "text": message_text,
        }

        response = client.post("/api/v2/chat/stream", data=request_data, format="json")
        assert response.status_code == 200

        # Consume the streaming response
        list(response.streaming_content)

        # Verify user message was saved
        user_msg = ChatMessage.objects.get(message_id=message_id)
        assert user_msg.role == "user"
        assert user_msg.content == message_text
        assert user_msg.user_id == user_id
        assert user_msg.session_id == session_id

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_assistant_message_persisted_to_db(self, mock_get_agent, client, secret, mock_agent):
        """Assistant response should be saved to ChatMessage table."""
        mock_get_agent.return_value = mock_agent

        user_id = "user_assist"
        session_id = "sess_assist"

        request_data = {
            "userId": create_test_token(user_id, secret),
            "sessionId": session_id,
            "messageId": "msg_assist_user",
            "timestamp": timezone.now().isoformat(),
            "text": "Hello",
        }

        response = client.post("/api/v2/chat/stream", data=request_data, format="json")
        assert response.status_code == 200

        # Consume the streaming response
        list(response.streaming_content)

        # Verify assistant message was saved
        assistant_msgs = ChatMessage.objects.filter(session_id=session_id, role="assistant")
        assert assistant_msgs.count() == 1
        assistant_msg = assistant_msgs.first()
        assert assistant_msg.content == "This is the assistant response."
        assert assistant_msg.user_id == user_id

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_user_and_assistant_messages_linked(self, mock_get_agent, client, secret, mock_agent):
        """User message should be linked to assistant response."""
        mock_get_agent.return_value = mock_agent

        user_id = "user_link"
        session_id = "sess_link"
        message_id = "msg_link_user"

        request_data = {
            "userId": create_test_token(user_id, secret),
            "sessionId": session_id,
            "messageId": message_id,
            "timestamp": timezone.now().isoformat(),
            "text": "Link test",
        }

        response = client.post("/api/v2/chat/stream", data=request_data, format="json")
        list(response.streaming_content)

        # Verify linking
        user_msg = ChatMessage.objects.get(message_id=message_id)
        assert user_msg.response_message is not None
        assert user_msg.response_message.role == "assistant"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_real_token_payload_uses_anonymized_id_for_history_and_persistence(
        self, mock_get_agent, client, secret, mock_agent
    ):
        """Tokens with raw Sefaria ids should read mixed rows and write anonymized rows."""
        raw_sefaria_user_id = 186013
        raw_sefaria_user_id_str = str(raw_sefaria_user_id)
        anonymized_user_id = hashlib.sha256(str(raw_sefaria_user_id).encode()).hexdigest()
        user_token = create_test_token(
            anonymized_user_id,
            secret,
            payload_override={"user_id": raw_sefaria_user_id},
        )
        session_id = "sess_existing_raw_user"
        old_message_id = "msg_existing_raw_user"
        new_message_id = "msg_new_anonymized_user"
        mock_get_agent.return_value = mock_agent

        ChatSession.objects.create(
            session_id=session_id,
            user_id=raw_sefaria_user_id_str,
            turn_count=1,
            message_count=1,
        )
        ChatMessage.objects.create(
            message_id=old_message_id,
            session_id=session_id,
            user_id=raw_sefaria_user_id_str,
            role="user",
            content="Old conversation message",
        )

        history_response = client.get(
            "/api/history",
            data={"userId": user_token, "sessionId": session_id, "limit": 20},
        )

        assert history_response.status_code == 200
        assert [message["messageId"] for message in history_response.data["messages"]] == [
            old_message_id
        ]
        assert history_response.data["messages"][0]["userId"] == raw_sefaria_user_id_str

        stream_response = client.post(
            "/api/v2/chat/stream",
            data={
                "userId": user_token,
                "sessionId": session_id,
                "messageId": new_message_id,
                "timestamp": timezone.now().isoformat(),
                "text": "New conversation message",
            },
            format="json",
        )
        assert stream_response.status_code == 200
        list(stream_response.streaming_content)

        assert ChatSession.objects.get(session_id=session_id).user_id == anonymized_user_id
        persisted_user_ids = set(
            ChatMessage.objects.filter(session_id=session_id).values_list("user_id", flat=True)
        )
        assert persisted_user_ids == {raw_sefaria_user_id_str, anonymized_user_id}
        assert ChatMessage.objects.get(message_id=new_message_id).user_id == anonymized_user_id

        ctx = mock_agent.send_message.call_args.kwargs["context"]
        assert ctx.user_id == anonymized_user_id
        assert ctx.sefaria_user_id == raw_sefaria_user_id_str


@pytest.mark.django_db
class TestStreamingEndpointSSEFormat:
    """Tests for Server-Sent Events format."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @pytest.fixture
    def mock_agent(self):
        mock = MagicMock()
        mock.send_message = AsyncMock(
            return_value=AgentResponse(
                content="SSE test response",
                tool_calls=[],
                latency_ms=50,
                trace_id="trace_sse",
            )
        )
        return mock

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_response_is_sse_format(self, mock_get_agent, client, secret, mock_agent):
        """Response should be in Server-Sent Events format."""
        mock_get_agent.return_value = mock_agent

        request_data = {
            "userId": create_test_token("user_sse", secret),
            "sessionId": "sess_sse",
            "messageId": "msg_sse",
            "timestamp": timezone.now().isoformat(),
            "text": "SSE test",
        }

        response = client.post("/api/v2/chat/stream", data=request_data, format="json")

        assert response.status_code == 200
        assert response["Content-Type"] == "text/event-stream"
        assert response["Cache-Control"] == "no-cache"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_sse_contains_message_event(self, mock_get_agent, client, secret, mock_agent):
        """SSE stream should contain a message event with response data."""
        mock_get_agent.return_value = mock_agent

        request_data = {
            "userId": create_test_token("user_sse2", secret),
            "sessionId": "sess_sse2",
            "messageId": "msg_sse2",
            "timestamp": timezone.now().isoformat(),
            "text": "Final message test",
        }

        response = client.post("/api/v2/chat/stream", data=request_data, format="json")

        # Collect all SSE events
        content = b"".join(response.streaming_content).decode("utf-8")

        # Should contain message event
        assert "event: message" in content

        # Parse the message event data
        for line in content.split("\n"):
            if line.startswith("data: ") and "markdown" in line:
                data = json.loads(line[6:])
                assert data["markdown"] == "SSE test response"
                assert "messageId" in data
                assert "sessionId" in data
                break


@pytest.mark.django_db
class TestStreamingEndpointErrorHandling:
    """Tests for error handling in streaming endpoint."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_agent_error_returns_error_event(self, mock_get_agent, client, secret):
        """Agent error should return SSE error event."""
        mock_agent = MagicMock()
        mock_agent.send_message = AsyncMock(side_effect=Exception("Agent crashed"))
        mock_get_agent.return_value = mock_agent

        request_data = {
            "userId": create_test_token("user_error", secret),
            "sessionId": "sess_error",
            "messageId": "msg_error",
            "timestamp": timezone.now().isoformat(),
            "text": "This will fail",
        }

        with patch("chat.V2.views.logger") as mock_logger:
            response = client.post("/api/v2/chat/stream", data=request_data, format="json")

            # Still returns 200 for SSE (error is in the stream)
            assert response.status_code == 200

            content = b"".join(response.streaming_content).decode("utf-8")
            mock_logger.exception.assert_called_once()
        assert "event: error" in content

    def test_missing_required_fields_returns_400(self, client):
        """Missing required fields should return 400."""
        response = client.post(
            "/api/v2/chat/stream",
            data={"userId": "token", "sessionId": "sess"},  # Missing text, messageId, timestamp
            format="json",
        )

        assert response.status_code == 400
        assert "error" in response.data

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_text_too_long_returns_400(self, client, secret):
        """Text exceeding max length should return 400."""
        request_data = {
            "userId": create_test_token("user_long", secret),
            "sessionId": "sess_long",
            "messageId": "msg_long",
            "timestamp": timezone.now().isoformat(),
            "text": "x" * 10001,  # Max is 10000
        }

        response = client.post("/api/v2/chat/stream", data=request_data, format="json")

        assert response.status_code == 400


@pytest.mark.django_db
class TestStreamingEndpointOriginPropagation:
    """Tests for origin field propagation through the streaming endpoint."""

    @pytest.fixture
    def client(self):
        from rest_framework.test import APIClient

        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @pytest.fixture
    def mock_agent(self):
        mock = MagicMock()
        mock.send_message = AsyncMock(
            return_value=AgentResponse(
                content="Response",
                tool_calls=[],
                latency_ms=100,
                trace_id="trace_123",
            )
        )
        return mock

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_origin_from_context_propagates_to_agent(
        self, mock_get_agent, client, secret, mock_agent
    ):
        """Origin in request body context should propagate to the agent MessageContext."""

        mock_get_agent.return_value = mock_agent

        response = client.post(
            "/api/v2/chat/stream",
            data={
                "userId": create_test_token("user_origin", secret),
                "sessionId": "sess_origin_test",
                "messageId": "msg_origin_test",
                "timestamp": timezone.now().isoformat(),
                "text": "Hello",
                "context": {"origin": "eval"},
            },
            format="json",
        )

        assert response.status_code == 200
        list(response.streaming_content)  # consume to run the SSE generator

        ctx = mock_agent.send_message.call_args.kwargs["context"]
        assert ctx.origin == "eval"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_missing_origin_defaults_to_dev(self, mock_get_agent, client, secret, mock_agent):
        """Missing origin in context should default to DEFAULT_ORIGIN."""
        from chat.V2.origin import DEFAULT_ORIGIN

        mock_get_agent.return_value = mock_agent

        response = client.post(
            "/api/v2/chat/stream",
            data={
                "userId": create_test_token("user_noorigin", secret),
                "sessionId": "sess_noorigin_test",
                "messageId": "msg_noorigin_test",
                "timestamp": timezone.now().isoformat(),
                "text": "Hello",
                "context": {},
            },
            format="json",
        )

        assert response.status_code == 200
        list(response.streaming_content)

        ctx = mock_agent.send_message.call_args.kwargs["context"]
        assert ctx.origin == DEFAULT_ORIGIN


@pytest.mark.django_db
class TestStreamingEndpointIsStaffPropagation:
    """Tests for is_staff field propagation through the streaming endpoint."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @pytest.fixture
    def mock_agent(self):
        mock = MagicMock()
        mock.send_message = AsyncMock(
            return_value=AgentResponse(
                content="Response",
                tool_calls=[],
                latency_ms=100,
                trace_id="trace_123",
            )
        )
        return mock

    def _post_staff(self, client, secret, tag, sefaria_id, context):
        response = client.post(
            "/api/v2/chat/stream",
            data={
                "userId": create_test_token(
                    f"user_{tag}",
                    secret,
                    payload_override={"user_id": sefaria_id} if sefaria_id else None,
                ),
                "sessionId": f"sess_{tag}",
                "messageId": f"msg_{tag}",
                "timestamp": timezone.now().isoformat(),
                "text": "Hello",
                "context": context,
            },
            format="json",
        )
        assert response.status_code == 200
        list(response.streaming_content)

    @override_settings(
        CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens", LABS_STAFF_USER_IDS=("42",)
    )
    @patch("chat.V2.views.get_agent_service")
    def test_is_staff_comes_from_the_verified_actor(
        self, mock_get_agent, client, secret, mock_agent
    ):
        """A listed staff user is staff even when the client omits isStaff."""
        mock_get_agent.return_value = mock_agent
        self._post_staff(client, secret, "staff_ok", "42", {})
        assert mock_agent.send_message.call_args.kwargs["context"].is_staff is True

    @override_settings(
        CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens", LABS_STAFF_USER_IDS=("42",)
    )
    @patch("chat.V2.views.get_agent_service")
    def test_client_sent_is_staff_is_ignored(self, mock_get_agent, client, secret, mock_agent):
        """isStaff=true from an unlisted user must not mark the trace as staff."""
        mock_get_agent.return_value = mock_agent
        self._post_staff(client, secret, "staff_fake", "99", {"isStaff": True})
        assert mock_agent.send_message.call_args.kwargs["context"].is_staff is False

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_missing_is_staff_defaults_to_false(self, mock_get_agent, client, secret, mock_agent):
        mock_get_agent.return_value = mock_agent
        self._post_staff(client, secret, "nostaff", None, {})
        assert mock_agent.send_message.call_args.kwargs["context"].is_staff is False

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_user_token_and_user_id_propagate_to_agent_context(
        self, mock_get_agent, client, secret, mock_agent
    ):
        """The agent context should retain both user_id and the encrypted user token."""
        user_token = create_test_token(
            "hashed-user-id", secret, payload_override={"user_id": 186013}
        )
        mock_get_agent.return_value = mock_agent

        response = client.post(
            "/api/v2/chat/stream",
            data={
                "userId": user_token,
                "sessionId": "sess_user_context_test",
                "messageId": "msg_user_context_test",
                "timestamp": timezone.now().isoformat(),
                "text": "Hello",
                "context": {},
            },
            format="json",
        )

        assert response.status_code == 200
        list(response.streaming_content)

        ctx = mock_agent.send_message.call_args.kwargs["context"]
        assert ctx.user_id == "hashed-user-id"
        assert ctx.sefaria_user_id == "186013"
        assert ctx.encrypted_user_token == user_token


@pytest.mark.django_db
class TestStreamingEndpointLabsPropagation:
    """Tests for Labs field propagation through the streaming endpoint."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @pytest.fixture
    def mock_agent(self):
        mock = MagicMock()
        mock.send_message = AsyncMock(
            return_value=AgentResponse(
                content="Response",
                tool_calls=[],
                latency_ms=100,
                trace_id="trace_123",
            )
        )
        return mock

    def _post_labs(self, client, secret, mock_agent, tag, sefaria_id, context):
        payload_override = {"user_id": sefaria_id} if sefaria_id else None
        response = client.post(
            "/api/v2/chat/stream",
            data={
                "userId": create_test_token(
                    f"user_{tag}", secret, payload_override=payload_override
                ),
                "sessionId": f"sess_{tag}",
                "messageId": f"msg_{tag}",
                "timestamp": timezone.now().isoformat(),
                "text": "Hello",
                "context": context,
            },
            format="json",
        )
        assert response.status_code == 200
        list(response.streaming_content)
        return mock_agent.send_message.call_args.kwargs["context"]

    @override_settings(
        CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens", LABS_STAFF_USER_IDS=("42",)
    )
    @patch("chat.V2.views.get_agent_service")
    def test_labs_on_for_listed_staff_user(self, mock_get_agent, client, secret, mock_agent):
        mock_get_agent.return_value = mock_agent
        ctx = self._post_labs(client, secret, mock_agent, "labs_staff", "42", {"labs": True})
        assert ctx.labs is True

    @override_settings(
        CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens", LABS_STAFF_USER_IDS=("42",)
    )
    @patch("chat.V2.views.get_agent_service")
    def test_labs_on_for_listed_staff_even_without_request_field(
        self, mock_get_agent, client, secret, mock_agent
    ):
        mock_get_agent.return_value = mock_agent
        ctx = self._post_labs(client, secret, mock_agent, "labs_staff2", "42", {})
        assert ctx.labs is True

    @override_settings(
        CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens", LABS_STAFF_USER_IDS=("42",)
    )
    @patch("chat.V2.views.get_agent_service")
    def test_labs_off_for_signed_in_non_staff_despite_request(
        self, mock_get_agent, client, secret, mock_agent
    ):
        mock_get_agent.return_value = mock_agent
        ctx = self._post_labs(
            client, secret, mock_agent, "labs_other", "99", {"labs": True, "isStaff": True}
        )
        assert ctx.labs is False

    @override_settings(
        CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens", LABS_STAFF_USER_IDS=("42",)
    )
    @patch("chat.V2.views.get_agent_service")
    def test_labs_off_without_sefaria_id_despite_request(
        self, mock_get_agent, client, secret, mock_agent
    ):
        mock_get_agent.return_value = mock_agent
        ctx = self._post_labs(client, secret, mock_agent, "labs_noid", None, {"labs": True})
        assert ctx.labs is False

    @override_settings(
        CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens", LABS_STAFF_USER_IDS=()
    )
    @patch("chat.V2.views.get_agent_service")
    def test_labs_off_when_no_staff_configured(self, mock_get_agent, client, secret, mock_agent):
        mock_get_agent.return_value = mock_agent
        ctx = self._post_labs(client, secret, mock_agent, "labs_empty", "42", {"labs": True})
        assert ctx.labs is False

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_labs_defaults_to_false(self, mock_get_agent, client, secret, mock_agent):
        mock_get_agent.return_value = mock_agent

        response = client.post(
            "/api/v2/chat/stream",
            data={
                "userId": create_test_token("user_no_labs", secret),
                "sessionId": "sess_no_labs_test",
                "messageId": "msg_no_labs_test",
                "timestamp": timezone.now().isoformat(),
                "text": "Hello",
                "context": {},
            },
            format="json",
        )

        assert response.status_code == 200
        list(response.streaming_content)

        ctx = mock_agent.send_message.call_args.kwargs["context"]
        assert ctx.labs is False


@pytest.mark.django_db
class TestStreamingEndpointRecovery:
    """Tests for persisted-response recovery after stream interruption."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_summary_failure_does_not_block_final_message(self, client, secret):
        """Assistant response should still stream when summary update fails."""
        mock_agent = MagicMock()
        mock_agent.send_message = AsyncMock(
            return_value=AgentResponse(
                content="Recovered despite summary failure",
                tool_calls=[],
                latency_ms=80,
                trace_id="trace_summary_fail",
            )
        )

        request_data = {
            "userId": create_test_token("user_summary_fail", secret),
            "sessionId": "sess_summary_fail",
            "messageId": "msg_summary_fail",
            "timestamp": timezone.now().isoformat(),
            "text": "Hello",
        }

        with patch("chat.V2.views.get_agent_service", return_value=mock_agent):
            with patch("chat.V2.views.get_summary_service") as mock_summary_service:
                with patch("chat.V2.views.logger") as mock_logger:
                    mock_summary_service.return_value.update_summary.side_effect = Exception(
                        "summary db error"
                    )

                    response = client.post("/api/v2/chat/stream", data=request_data, format="json")
                    content = b"".join(response.streaming_content).decode("utf-8")

        assert response.status_code == 200
        assert "event: message" in content
        assert "Recovered despite summary failure" in content
        mock_logger.exception.assert_called_once()

        session = ChatSession.objects.get(session_id="sess_summary_fail")
        user_msg = ChatMessage.objects.get(message_id="msg_summary_fail")
        assert session.summary_updated_at is None
        assert user_msg.response_message is not None
        assert user_msg.response_message.content == "Recovered despite summary failure"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_error_fallback_reply_is_not_summarized(self, client, secret):
        """The error fallback text must never reach the conversation summary."""
        from chat.V2.prompts.prompt_fragments import ERROR_FALLBACK_MESSAGE

        mock_agent = MagicMock()
        mock_agent.send_message = AsyncMock(
            return_value=AgentResponse(
                content=ERROR_FALLBACK_MESSAGE,
                tool_calls=[],
                latency_ms=80,
                trace_id="trace_fallback_summary",
            )
        )
        request_data = {
            "userId": create_test_token("user_fb_summary", secret),
            "sessionId": "sess_fb_summary",
            "messageId": "msg_fb_summary",
            "timestamp": timezone.now().isoformat(),
            "text": "Hello",
        }

        with patch("chat.V2.views.get_agent_service", return_value=mock_agent):
            with patch("chat.V2.views.get_summary_service") as mock_summary_service:
                response = client.post("/api/v2/chat/stream", data=request_data, format="json")
                content = b"".join(response.streaming_content).decode("utf-8")

        assert "event: message" in content
        mock_summary_service.return_value.update_summary.assert_not_called()
        session = ChatSession.objects.get(session_id="sess_fb_summary")
        assert session.summary_updated_at is None

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_recovery_endpoint_returns_linked_response(self, client, secret):
        """Recovery endpoint should return an already linked assistant response."""
        raw_sefaria_user_id = "186014"
        anonymized_user_id = hashlib.sha256(raw_sefaria_user_id.encode()).hexdigest()
        session = ChatSession.objects.create(
            session_id="sess_recover",
            user_id=raw_sefaria_user_id,
        )
        user_msg = ChatMessage.objects.create(
            message_id="msg_recover",
            session_id=session.session_id,
            user_id=session.user_id,
            turn_id="turn_recover",
            role=ChatMessage.Role.USER,
            content="Recover me",
        )
        assistant_msg = ChatMessage.objects.create(
            message_id="msg_recover_assistant",
            session_id=session.session_id,
            user_id=session.user_id,
            turn_id="turn_recover",
            role=ChatMessage.Role.ASSISTANT,
            content="Recovered response",
            latency_ms=123,
            tool_calls_count=0,
            status=ChatMessage.Status.SUCCESS,
        )
        user_msg.response_message = assistant_msg
        user_msg.save(update_fields=["response_message"])

        response = client.post(
            "/api/v2/chat/recover",
            data={
                "userId": create_test_token(
                    anonymized_user_id,
                    secret,
                    payload_override={"user_id": raw_sefaria_user_id},
                ),
                "sessionId": "sess_recover",
                "messageId": "msg_recover",
            },
            format="json",
        )

        assert response.status_code == 200
        assert response.data["status"] == "complete"
        assert response.data["message"]["markdown"] == "Recovered response"
        assert response.data["message"]["recovered"] is True

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_recovery_endpoint_links_response_by_turn(self, client, secret):
        """Recovery endpoint should repair linkage when assistant row exists by turn."""
        session = ChatSession.objects.create(session_id="sess_turn_recover", user_id="user_turn")
        user_msg = ChatMessage.objects.create(
            message_id="msg_turn_recover",
            session_id=session.session_id,
            user_id=session.user_id,
            turn_id="turn_turn_recover",
            role=ChatMessage.Role.USER,
            content="Recover by turn",
        )
        assistant_msg = ChatMessage.objects.create(
            message_id="msg_turn_assistant",
            session_id=session.session_id,
            user_id=session.user_id,
            turn_id="turn_turn_recover",
            role=ChatMessage.Role.ASSISTANT,
            content="Recovered by turn",
            latency_ms=77,
            tool_calls_count=0,
            status=ChatMessage.Status.SUCCESS,
        )

        response = client.post(
            "/api/v2/chat/recover",
            data={
                "userId": create_test_token("user_turn", secret),
                "sessionId": "sess_turn_recover",
                "messageId": "msg_turn_recover",
            },
            format="json",
        )

        assert response.status_code == 200
        assert response.data["status"] == "complete"
        assert response.data["message"]["messageId"] == assistant_msg.message_id

        user_msg.refresh_from_db()
        assert user_msg.response_message_id == assistant_msg.id

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_recovery_endpoint_reports_running_when_heartbeat_is_fresh(self, client, secret):
        """Recovery should expose a live running state while heartbeat is fresh."""
        session = ChatSession.objects.create(session_id="sess_running", user_id="user_running")
        ChatMessage.objects.create(
            message_id="msg_running",
            session_id=session.session_id,
            user_id=session.user_id,
            turn_id="turn_running",
            role=ChatMessage.Role.USER,
            content="Still running",
            processing_state=ChatMessage.ProcessingState.RUNNING,
            processing_started_at=timezone.now() - timedelta(seconds=5),
            processing_heartbeat_at=timezone.now() - timedelta(seconds=2),
        )

        response = client.post(
            "/api/v2/chat/recover",
            data={
                "userId": create_test_token("user_running", secret),
                "sessionId": "sess_running",
                "messageId": "msg_running",
            },
            format="json",
        )

        assert response.status_code == 200
        assert response.data["status"] == "running"
        assert response.data["requestFound"] is True
        assert response.data["heartbeatTimeoutMs"] == 90000
        assert response.data["heartbeatAgeMs"] < response.data["heartbeatTimeoutMs"]

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_recovery_endpoint_reports_stale_when_heartbeat_expires(self, client, secret):
        """Recovery should stop polling once the server-side heartbeat is stale."""
        session = ChatSession.objects.create(session_id="sess_stale", user_id="user_stale")
        ChatMessage.objects.create(
            message_id="msg_stale",
            session_id=session.session_id,
            user_id=session.user_id,
            turn_id="turn_stale",
            role=ChatMessage.Role.USER,
            content="Went stale",
            processing_state=ChatMessage.ProcessingState.RUNNING,
            processing_started_at=timezone.now() - timedelta(minutes=3),
            processing_heartbeat_at=timezone.now() - timedelta(minutes=2),
        )

        response = client.post(
            "/api/v2/chat/recover",
            data={
                "userId": create_test_token("user_stale", secret),
                "sessionId": "sess_stale",
                "messageId": "msg_stale",
            },
            format="json",
        )

        assert response.status_code == 200
        assert response.data["status"] == "stale"
        assert response.data["requestFound"] is True
        assert response.data["heartbeatTimeoutMs"] == 90000
        assert response.data["heartbeatAgeMs"] >= response.data["heartbeatTimeoutMs"]


@pytest.mark.django_db
class TestChatClientEventV2:
    """Tests for the client telemetry ingestion endpoint."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.logger")
    def test_valid_event_emits_telemetry(self, mock_logger, client, secret):
        response = client.post(
            "/api/v2/chat/client-event",
            data={
                "userId": create_test_token("user_event_ok", secret),
                "sessionId": "sess_event_ok",
                "messageId": "msg_event_ok",
                "timestamp": timezone.now().isoformat(),
                "event": "stream_missing_final_message",
                "context": {
                    "pageUrl": "https://www.sefaria.org/topics/shabbat?tab=sources",
                    "clientVersion": "1.0.0",
                    "locale": "en-US",
                },
            },
            format="json",
        )

        assert response.status_code == 200
        assert response.data == {"success": True}
        mock_logger.warning.assert_called_once()
        assert mock_logger.warning.call_args.kwargs["extra"]["page_url"] == "/topics/shabbat"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_invalid_token_is_rejected(self, client):
        response = client.post(
            "/api/v2/chat/client-event",
            data={
                "userId": "not-a-valid-token",
                "sessionId": "sess_event_invalid_auth",
                "messageId": "msg_event_invalid_auth",
                "timestamp": timezone.now().isoformat(),
                "event": "stream_missing_final_message",
            },
            format="json",
        )

        assert response.status_code == 401
        assert response.data["error"] == "invalid_userId"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_missing_required_field_returns_validation_error(self, client, secret):
        response = client.post(
            "/api/v2/chat/client-event",
            data={
                "userId": create_test_token("user_event_invalid", secret),
                "sessionId": "sess_event_invalid",
                "messageId": "msg_event_invalid",
                "timestamp": timezone.now().isoformat(),
            },
            format="json",
        )

        assert response.status_code == 400
        assert response.data["error"] == "Invalid request"


@pytest.mark.django_db
class TestChatFeedbackV2:
    """Feedback is authenticated and only accepted for sessions the actor owns."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @pytest.fixture
    def feedback_payload(self):
        def build(user_token, session_id):
            return {
                "traceId": "trace_fb_1",
                "score": "up",
                "userId": user_token,
                "sessionId": session_id,
                "messageId": "msg_fb_1",
                "comment": "",
                "feedbackReason": "",
            }

        return build

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views._get_bt_logger")
    def test_invalid_token_returns_401_and_skips_logging(
        self, mock_get_bt_logger, client, feedback_payload
    ):
        response = client.post(
            "/api/v2/chat/feedback",
            data=feedback_payload("not-a-valid-token", "sess_fb_invalid"),
            format="json",
        )

        assert response.status_code == 401
        assert response.data["error"] == "invalid_userId"
        mock_get_bt_logger.assert_not_called()

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views._get_bt_logger")
    def test_other_users_session_returns_403_and_skips_logging(
        self, mock_get_bt_logger, client, secret, feedback_payload
    ):
        ChatSession.objects.create(session_id="sess_fb_other", user_id="user_fb_other")

        response = client.post(
            "/api/v2/chat/feedback",
            data=feedback_payload(create_test_token("user_fb_owner", secret), "sess_fb_other"),
            format="json",
        )

        assert response.status_code == 403
        mock_get_bt_logger.assert_not_called()

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views._get_bt_logger")
    def test_unknown_session_returns_403(
        self, mock_get_bt_logger, client, secret, feedback_payload
    ):
        response = client.post(
            "/api/v2/chat/feedback",
            data=feedback_payload(create_test_token("user_fb_owner", secret), "sess_fb_missing"),
            format="json",
        )

        assert response.status_code == 403
        mock_get_bt_logger.assert_not_called()

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views._get_bt_logger")
    def test_own_session_is_logged_with_authenticated_user_id(
        self, mock_get_bt_logger, client, secret, feedback_payload
    ):
        ChatSession.objects.create(session_id="sess_fb_own", user_id="user_fb_owner")
        ChatMessage.objects.create(
            message_id="msg_fb_1",
            session_id="sess_fb_own",
            user_id="user_fb_owner",
            role=ChatMessage.Role.ASSISTANT,
            content="answer",
        )
        bt_logger = MagicMock()
        mock_get_bt_logger.return_value = bt_logger

        response = client.post(
            "/api/v2/chat/feedback",
            data=feedback_payload(create_test_token("user_fb_owner", secret), "sess_fb_own"),
            format="json",
        )

        assert response.status_code == 200
        assert response.data == {"success": True}
        bt_logger.update_span.assert_called_once()
        assert bt_logger.update_span.call_args.kwargs["id"] == "trace_fb_1"
        metadata = bt_logger.update_span.call_args.kwargs["metadata"]
        assert metadata["user_id"] == "user_fb_owner"
        assert metadata["session_id"] == "sess_fb_own"
        assert metadata["feedback"] == "up"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views._get_bt_logger")
    def test_unknown_message_id_in_owned_session_returns_403_and_skips_logging(
        self, mock_get_bt_logger, client, secret, feedback_payload
    ):
        ChatSession.objects.create(session_id="sess_fb_nomsg", user_id="user_fb_owner")
        ChatMessage.objects.create(
            message_id="msg_fb_1",
            session_id="sess_fb_elsewhere",
            user_id="user_fb_owner",
            role=ChatMessage.Role.ASSISTANT,
            content="answer in another session",
        )

        response = client.post(
            "/api/v2/chat/feedback",
            data=feedback_payload(create_test_token("user_fb_owner", secret), "sess_fb_nomsg"),
            format="json",
        )

        assert response.status_code == 403
        mock_get_bt_logger.assert_not_called()


@pytest.mark.django_db
class TestComputeTurnCount:
    """Tests for _compute_turn_count and turn_number derivation."""

    def _make_session(self, session_id="sess_tc"):
        return ChatSession.objects.create(session_id=session_id, user_id="user_tc")

    def _add_successful_turn(self, session_id, n):
        """Create a linked user+assistant pair (counts as a completed turn)."""
        user_msg = ChatMessage.objects.create(
            message_id=f"msg_u_{n}",
            session_id=session_id,
            turn_id=f"turn_{n}",
            role=ChatMessage.Role.USER,
            content=f"User message {n}",
        )
        assistant_msg = ChatMessage.objects.create(
            message_id=f"msg_a_{n}",
            session_id=session_id,
            turn_id=f"turn_{n}",
            role=ChatMessage.Role.ASSISTANT,
            content=f"Assistant response {n}",
            status=ChatMessage.Status.SUCCESS,
        )
        user_msg.response_message = assistant_msg
        user_msg.save(update_fields=["response_message"])

    def test_first_turn_is_1(self):
        """No prior turns → turn_number should be 1."""
        self._make_session("sess_first")
        assert _compute_turn_count("sess_first") + 1 == 1

    def test_second_turn_is_2(self):
        """One prior successful turn → turn_number should be 2."""
        self._make_session("sess_second")
        self._add_successful_turn("sess_second", 1)
        assert _compute_turn_count("sess_second") + 1 == 2

    def test_failed_turn_not_counted(self):
        """A failed turn (no linked response) does not increment the count."""
        self._make_session("sess_failed")
        # Orphan user message — no response_message linked
        ChatMessage.objects.create(
            message_id="msg_u_failed",
            session_id="sess_failed",
            turn_id="turn_failed",
            role=ChatMessage.Role.USER,
            content="This turn failed",
        )
        assert _compute_turn_count("sess_failed") + 1 == 1


@pytest.mark.django_db
class TestAppetizerTimeMetric:
    """time_to_appetizer is emitted as a numeric Braintrust metric."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @pytest.fixture
    def mock_agent(self):
        mock = MagicMock()
        mock.send_message = AsyncMock(
            return_value=AgentResponse(
                content="Response",
                tool_calls=[],
                latency_ms=42,
                trace_id="trace_appetizer",
            )
        )
        return mock

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views._get_bt_logger")
    @patch("chat.V2.appetizer.appetizer_service.get_appetizer_service")
    @patch("chat.V2.views._create_traced_executor")
    @patch("chat.V2.views.get_agent_service")
    def test_time_to_appetizer_emitted_as_metric(
        self,
        mock_get_agent,
        mock_executor_cls,
        mock_get_appetizer,
        mock_bt_logger,
        client,
        secret,
        mock_agent,
    ):
        """When an appetizer is served, update_span receives a numeric
        metrics.time_to_appetizer (seconds, 1 decimal) — not just metadata."""
        from chat.V2.appetizer.appetizer_service import AppetizerResult, TopicInfo

        mock_get_agent.return_value = mock_agent

        # Run the appetizer thread inline so the metric is deterministic (no race).
        class _SyncExecutor:
            def __init__(self, *a, **k):
                pass

            def submit(self, fn, *a, **k):
                fn(*a, **k)

            def shutdown(self, *a, **k):
                pass

        # The appetizer takes the first executor (run inline); the agent takes the next.
        real_executors = [_SyncExecutor()]
        mock_executor_cls.side_effect = lambda *a, **k: (
            real_executors.pop() if real_executors else ThreadPoolExecutor(max_workers=1)
        )

        appetizer_service = MagicMock()
        appetizer_service.find_appetizer = AsyncMock(
            return_value=AppetizerResult(
                topics=[TopicInfo("shabbat", "Shabbat", "https://www.sefaria.org/topics/shabbat")],
                metrics={"total_ms": 120},
            )
        )
        mock_get_appetizer.return_value = appetizer_service

        bt_logger = MagicMock()
        mock_bt_logger.return_value = bt_logger

        request_data = {
            "userId": create_test_token("user_appetizer", secret),
            "sessionId": "sess_appetizer",
            "messageId": "msg_appetizer",
            "timestamp": timezone.now().isoformat(),
            "text": "Tell me about Shabbat",
        }

        response = client.post("/api/v2/chat/stream", data=request_data, format="json")
        assert response.status_code == 200
        list(response.streaming_content)

        # Find the update_span call that carried appetizer metrics.
        metric_calls = [c for c in bt_logger.update_span.call_args_list if "metrics" in c.kwargs]
        assert metric_calls, "expected update_span to be called with metrics"
        metrics = metric_calls[0].kwargs["metrics"]
        assert "time_to_appetizer" in metrics
        ttf = metrics["time_to_appetizer"]
        assert isinstance(ttf, float)
        assert ttf >= 0.0
        # One-decimal rounding.
        assert round(ttf, 1) == ttf


@pytest.mark.django_db
class TestAppetizerCostInTurnTotal:
    """The appetizer's LLM cost is part of the turn total, counted once."""

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views._get_bt_logger")
    @patch("chat.V2.appetizer.appetizer_service.get_appetizer_service")
    @patch("chat.V2.views._create_traced_executor")
    @patch("chat.V2.views.get_agent_service")
    def test_appetizer_cost_is_added_once_to_the_turn_total(
        self, mock_get_agent, mock_executor_cls, mock_get_appetizer, mock_bt_logger
    ):
        from chat.V2.appetizer.appetizer_service import AppetizerResult, TopicInfo
        from chat.V2.pricing import compute_cost, get_cost_accumulator

        agent_cost = 0.02
        mock_agent = MagicMock()
        mock_agent.send_message = AsyncMock(
            return_value=AgentResponse(
                content="Response",
                tool_calls=[],
                latency_ms=42,
                trace_id="trace_cost",
                total_cost_usd=agent_cost,
            )
        )
        mock_get_agent.return_value = mock_agent

        class _SyncExecutor:
            def __init__(self, *a, **k):
                pass

            def submit(self, fn, *a, **k):
                fn(*a, **k)

            def shutdown(self, *a, **k):
                pass

        # The appetizer takes the first executor (run inline); the agent takes the next.
        real_executors = [_SyncExecutor()]
        mock_executor_cls.side_effect = lambda *a, **k: (
            real_executors.pop() if real_executors else ThreadPoolExecutor(max_workers=1)
        )

        model = "claude-haiku-4-5-20251001"
        appetizer_cost = compute_cost(model, 1000, 100)

        async def find_appetizer(*args, **kwargs):
            # What tracked_messages_create does inside the appetizer call.
            accumulator = get_cost_accumulator()
            assert accumulator is not None, "no cost accumulator bound in the appetizer"
            accumulator.add(model, 1000, 100)
            return AppetizerResult(
                topics=[TopicInfo("shabbat", "Shabbat", "https://www.sefaria.org/topics/shabbat")],
                metrics={},
            )

        mock_get_appetizer.return_value.find_appetizer = find_appetizer
        mock_bt_logger.return_value = MagicMock()

        secret = "test-secret-key-for-tokens"
        response = APIClient().post(
            "/api/v2/chat/stream",
            data={
                "userId": create_test_token("user_cost", secret),
                "sessionId": "sess_cost",
                "messageId": "msg_cost",
                "timestamp": timezone.now().isoformat(),
                "text": "Tell me about Shabbat",
            },
            format="json",
        )
        assert response.status_code == 200
        list(response.streaming_content)

        reply = ChatMessage.objects.get(session_id="sess_cost", role=ChatMessage.Role.ASSISTANT)
        assert float(reply.total_cost_usd) == pytest.approx(agent_cost + appetizer_cost)


@pytest.mark.django_db
class TestLateAppetizerCost:
    """An appetizer that finishes after the row is saved still lands in the turn total."""

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views._get_bt_logger")
    @patch("chat.V2.appetizer.appetizer_service.get_appetizer_service")
    @patch("chat.V2.views._create_traced_executor")
    @patch("chat.V2.views.get_agent_service")
    def test_cost_arriving_after_persistence_is_back_patched(
        self, mock_get_agent, mock_executor_cls, mock_get_appetizer, mock_bt_logger
    ):
        from concurrent.futures import Future

        from chat.V2.pricing import compute_cost, get_cost_accumulator

        agent_cost = 0.02
        mock_agent = MagicMock()
        mock_agent.send_message = AsyncMock(
            return_value=AgentResponse(
                content="Response",
                tool_calls=[],
                latency_ms=42,
                trace_id="trace_late",
                total_cost_usd=agent_cost,
            )
        )
        mock_get_agent.return_value = mock_agent
        mock_bt_logger.return_value = MagicMock()

        deferred = {}

        class _DeferredExecutor:
            """Holds the appetizer back until the test lets it run."""

            def submit(self, fn, *a, **k):
                deferred["fn"] = fn
                deferred["future"] = Future()
                return deferred["future"]

            def shutdown(self, *a, **k):
                pass

        executors = [_DeferredExecutor()]
        mock_executor_cls.side_effect = lambda *a, **k: (
            executors.pop() if executors else ThreadPoolExecutor(max_workers=1)
        )

        model = "claude-haiku-4-5-20251001"
        late_cost = compute_cost(model, 1000, 100)

        async def find_appetizer(*args, **kwargs):
            get_cost_accumulator().add(model, 1000, 100)

        mock_get_appetizer.return_value.find_appetizer = find_appetizer

        secret = "test-secret-key-for-tokens"
        response = APIClient().post(
            "/api/v2/chat/stream",
            data={
                "userId": create_test_token("user_late", secret),
                "sessionId": "sess_late",
                "messageId": "msg_late",
                "timestamp": timezone.now().isoformat(),
                "text": "Tell me about Shabbat",
            },
            format="json",
        )
        list(response.streaming_content)

        reply = ChatMessage.objects.get(session_id="sess_late", role=ChatMessage.Role.ASSISTANT)
        assert float(reply.total_cost_usd) == pytest.approx(agent_cost)
        session = ChatSession.objects.get(session_id="sess_late")
        assert float(session.total_cost_usd) == pytest.approx(agent_cost)

        # The appetizer finishes only now, after the response was persisted.
        deferred["fn"]()
        deferred["future"].set_result(None)

        reply.refresh_from_db()
        assert float(reply.total_cost_usd) == pytest.approx(agent_cost + late_cost)
        session.refresh_from_db()
        assert float(session.total_cost_usd) == pytest.approx(agent_cost + late_cost)


@pytest.mark.django_db
class TestAppetizerUsesTracedExecutor:
    """The appetizer thread runs in the traced executor so its spans join the trace."""

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views._get_bt_logger")
    @patch("chat.V2.views.get_agent_service")
    def test_appetizer_submitted_to_traced_executor(self, mock_get_agent, mock_bt_logger):
        mock_agent = MagicMock()
        mock_agent.send_message = AsyncMock(
            return_value=AgentResponse(
                content="Response", tool_calls=[], latency_ms=1, trace_id="t_traced"
            )
        )
        mock_get_agent.return_value = mock_agent
        mock_bt_logger.return_value = MagicMock()

        with patch("chat.V2.views._create_traced_executor") as factory:
            factory.side_effect = lambda: ThreadPoolExecutor(max_workers=1)
            response = APIClient().post(
                "/api/v2/chat/stream",
                data={
                    "userId": create_test_token("user_traced", "test-secret-key-for-tokens"),
                    "sessionId": "sess_traced",
                    "messageId": "msg_traced",
                    "timestamp": timezone.now().isoformat(),
                    "text": "Tell me about Shabbat",
                },
                format="json",
            )
            list(response.streaming_content)
        # One executor for the appetizer, one for the agent turn.
        assert factory.call_count == 2


@pytest.mark.django_db
class TestAppetizerRootSpan:
    """The appetizer gets its own root span; the agent trace keeps chat-agent as its root."""

    @staticmethod
    def _post(suffix):
        response = APIClient().post(
            "/api/v2/chat/stream",
            data={
                "userId": create_test_token(f"user_{suffix}", "test-secret-key-for-tokens"),
                "sessionId": f"sess_{suffix}",
                "messageId": f"msg_{suffix}",
                "timestamp": timezone.now().isoformat(),
                "text": "Tell me about Shabbat",
            },
            format="json",
        )
        list(response.streaming_content)

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views._get_bt_logger")
    @patch("chat.V2.appetizer.appetizer_service.get_appetizer_service")
    @patch("chat.V2.views.get_agent_service")
    def test_appetizer_runs_under_its_own_root_span_and_no_turn_span_exists(
        self, mock_get_agent, mock_get_appetizer, mock_bt_logger
    ):
        started = []
        appetizer_span = MagicMock()
        appetizer_span.__enter__.return_value = appetizer_span
        mock_bt_logger.return_value.start_span.side_effect = lambda **kw: (
            started.append(kw) or appetizer_span
        )
        seen = {}

        async def find_appetizer(*args, **kwargs):
            seen["inside_span"] = appetizer_span.__enter__.called and not (
                appetizer_span.__exit__.called
            )

        mock_get_appetizer.return_value.find_appetizer = find_appetizer
        mock_get_agent.return_value.send_message = AsyncMock(
            return_value=AgentResponse(
                content="Response", tool_calls=[], latency_ms=1, trace_id="t"
            )
        )

        self._post("root")

        assert [kw["name"] for kw in started] == ["appetizer"]
        assert started[0]["metadata"] == {"session_id": "sess_root", "message_id": "msg_root"}
        assert seen["inside_span"] is True
        appetizer_span.__exit__.assert_called_once()

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views._get_bt_logger")
    @patch("chat.V2.appetizer.appetizer_service.get_appetizer_service")
    @patch("chat.V2.views.get_agent_service")
    def test_appetizer_still_runs_when_the_span_cannot_open(
        self, mock_get_agent, mock_get_appetizer, mock_bt_logger
    ):
        mock_bt_logger.return_value.start_span.side_effect = RuntimeError("boom")
        ran = []

        async def find_appetizer(*args, **kwargs):
            ran.append(True)

        mock_get_appetizer.return_value.find_appetizer = find_appetizer
        mock_get_agent.return_value.send_message = AsyncMock(
            return_value=AgentResponse(
                content="Response", tool_calls=[], latency_ms=1, trace_id="t"
            )
        )

        self._post("nospan")

        assert ran == [True]


@pytest.mark.django_db
class TestChatCancelV2:
    """Tests for POST /api/v2/chat/cancel."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    def _make_turn(self, processing_state):
        ChatSession.objects.create(session_id="sess_cancel", user_id="user_cancel")
        return ChatMessage.objects.create(
            message_id="msg_cancel",
            session_id="sess_cancel",
            user_id="user_cancel",
            turn_id="turn_cancel",
            role=ChatMessage.Role.USER,
            content="Stop me",
            processing_state=processing_state,
        )

    def _post(self, client, secret, message_id="msg_cancel"):
        return client.post(
            "/api/v2/chat/cancel",
            data={
                "userId": create_test_token("user_cancel", secret),
                "sessionId": "sess_cancel",
                "messageId": message_id,
            },
            format="json",
        )

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_cancels_a_running_turn(self, client, secret):
        user_msg = self._make_turn(ChatMessage.ProcessingState.RUNNING)

        response = self._post(client, secret)

        assert response.status_code == 200
        assert response.data["status"] == "cancelled"
        user_msg.refresh_from_db()
        assert user_msg.processing_state == ChatMessage.ProcessingState.CANCELLED
        assert user_msg.processing_finished_at is not None

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_cancels_a_turn_that_has_only_started(self, client, secret):
        user_msg = self._make_turn(ChatMessage.ProcessingState.STARTED)

        response = self._post(client, secret)

        assert response.data["status"] == "cancelled"
        user_msg.refresh_from_db()
        assert user_msg.processing_state == ChatMessage.ProcessingState.CANCELLED

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_completed_turn_is_left_alone(self, client, secret):
        """A stop that races a finished answer must not rewrite the completed row."""
        user_msg = self._make_turn(ChatMessage.ProcessingState.COMPLETED)

        response = self._post(client, secret)

        assert response.status_code == 200
        assert response.data["status"] == "complete"
        assert response.data["processingState"] == ChatMessage.ProcessingState.COMPLETED
        user_msg.refresh_from_db()
        assert user_msg.processing_state == ChatMessage.ProcessingState.COMPLETED

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_double_cancel_is_idempotent(self, client, secret):
        self._make_turn(ChatMessage.ProcessingState.RUNNING)

        assert self._post(client, secret).data["status"] == "cancelled"
        second = self._post(client, secret)

        assert second.status_code == 200
        assert second.data["status"] == "cancelled"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_unknown_message_returns_404(self, client, secret):
        self._make_turn(ChatMessage.ProcessingState.RUNNING)

        response = self._post(client, secret, message_id="msg_does_not_exist")

        assert response.status_code == 404
        assert response.data["status"] == "not_found"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    def test_another_users_turn_cannot_be_cancelled(self, client, secret):
        user_msg = self._make_turn(ChatMessage.ProcessingState.RUNNING)

        response = client.post(
            "/api/v2/chat/cancel",
            data={
                "userId": create_test_token("someone_else", secret),
                "sessionId": "sess_cancel",
                "messageId": "msg_cancel",
            },
            format="json",
        )

        assert response.status_code == 404
        user_msg.refresh_from_db()
        assert user_msg.processing_state == ChatMessage.ProcessingState.RUNNING

    def test_invalid_token_is_rejected(self, client):
        self._make_turn(ChatMessage.ProcessingState.RUNNING)

        response = client.post(
            "/api/v2/chat/cancel",
            data={
                "userId": "not-a-real-token",
                "sessionId": "sess_cancel",
                "messageId": "msg_cancel",
            },
            format="json",
        )

        assert response.status_code == 401

    def test_missing_fields_are_rejected(self, client):
        response = client.post(
            "/api/v2/chat/cancel", data={"sessionId": "sess_cancel"}, format="json"
        )

        assert response.status_code == 400


@pytest.mark.django_db
class TestStreamingEndpointCancellation:
    """The stream's behaviour when the agent raises TurnCancelled."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @staticmethod
    def _request_data(secret):
        return {
            "userId": create_test_token("user_stop", secret),
            "sessionId": "sess_stop",
            "messageId": "msg_stop",
            "timestamp": timezone.now().isoformat(),
            "text": "Long question",
        }

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_cancelled_turn_persists_no_assistant_message(self, mock_get_agent, client, secret):
        agent = MagicMock()
        agent.send_message = AsyncMock(side_effect=TurnCancelled())
        mock_get_agent.return_value = agent

        response = client.post(
            "/api/v2/chat/stream", data=self._request_data(secret), format="json"
        )
        body = b"".join(response.streaming_content).decode()

        assert "event: cancelled" in body
        assert "event: message" not in body
        assert not ChatMessage.objects.filter(
            session_id="sess_stop", role=ChatMessage.Role.ASSISTANT
        ).exists()

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_cancelled_turn_is_recorded_on_the_user_message(self, mock_get_agent, client, secret):
        """This flag is what a later history load reads to redraw the stop note."""
        agent = MagicMock()
        agent.send_message = AsyncMock(side_effect=TurnCancelled())
        mock_get_agent.return_value = agent

        response = client.post(
            "/api/v2/chat/stream", data=self._request_data(secret), format="json"
        )
        list(response.streaming_content)

        user_msg = ChatMessage.objects.get(message_id="msg_stop")
        assert user_msg.processing_state == ChatMessage.ProcessingState.CANCELLED

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_cancel_check_is_passed_to_the_agent(self, mock_get_agent, client, secret):
        """Without this the agent has no way to notice a stop mid-run."""
        agent = MagicMock()
        agent.send_message = AsyncMock(
            return_value=AgentResponse(content="Answer", tool_calls=[], latency_ms=10)
        )
        mock_get_agent.return_value = agent

        response = client.post(
            "/api/v2/chat/stream", data=self._request_data(secret), format="json"
        )
        list(response.streaming_content)

        should_cancel = agent.send_message.await_args.kwargs["should_cancel"]
        assert callable(should_cancel)
        assert should_cancel() is False


@pytest.mark.django_db(transaction=True)
class TestStreamingCancelPropagation:
    """End-to-end: a POST to /chat/cancel actually stops a running agent.

    Exercises the real machinery — the database flag, the SSE loop's poll, and
    the in-process relay to the agent thread — rather than raising TurnCancelled
    directly the way the mocked tests above do.
    """

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_cancel_request_stops_a_running_agent(self, mock_get_agent, client, secret):
        observed = {"polls": 0, "saw_cancel": False}
        acknowledged = threading.Event()

        async def slow_send_message(*, should_cancel=None, **kwargs):
            # Stand-in for the SDK loop: works until told to stop.
            for _ in range(400):  # ~20s ceiling so a bug fails the test, not hangs it
                observed["polls"] += 1
                if should_cancel and should_cancel():
                    observed["saw_cancel"] = True
                    acknowledged.set()
                    raise TurnCancelled()
                await asyncio.sleep(0.05)
            return AgentResponse(content="Never reached", tool_calls=[], latency_ms=0)

        agent = MagicMock()
        agent.send_message = slow_send_message
        mock_get_agent.return_value = agent

        response = client.post(
            "/api/v2/chat/stream",
            data={
                "userId": create_test_token("user_prop", secret),
                "sessionId": "sess_prop",
                "messageId": "msg_prop",
                "timestamp": timezone.now().isoformat(),
                "text": "Take your time",
            },
            format="json",
        )
        stream = response.streaming_content

        # Pull the proxy-flush comment so the generator has started the agent.
        next(stream)

        cancel = client.post(
            "/api/v2/chat/cancel",
            data={
                "userId": create_test_token("user_prop", secret),
                "sessionId": "sess_prop",
                "messageId": "msg_prop",
            },
            format="json",
        )
        assert cancel.data["status"] == "cancelled"

        body = b"".join(stream).decode()

        assert acknowledged.wait(2), "agent never observed the cancel flag"
        assert "event: cancelled" in body
        assert "event: message" not in body
        assert not ChatMessage.objects.filter(
            session_id="sess_prop", role=ChatMessage.Role.ASSISTANT
        ).exists()


@pytest.mark.django_db
class TestStreamingAcceptedStopWins:
    """An accepted stop rejects an answer returned later by the worker."""

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_summary_service")
    @patch("chat.V2.views.get_agent_service")
    def test_late_response_cannot_overwrite_accepted_stop(
        self, mock_get_agent, mock_get_summary, client, secret
    ):
        cancel_done = threading.Event()

        async def responds_despite_cancel(*, should_cancel=None, **kwargs):
            # Stands in for the guardrail's early return: ignores should_cancel
            # entirely and hands back a perfectly good response after the stop.
            cancel_done.wait(timeout=10)
            return AgentResponse(
                content="Blocked by guardrail", tool_calls=[], latency_ms=5, trace_id="t_late"
            )

        agent = MagicMock()
        agent.send_message = responds_despite_cancel
        mock_get_agent.return_value = agent
        # Return a real string so that, if the guard regresses, the success path
        # runs to completion and the assertions below report the actual problem
        # rather than the summary mock blowing up mid-transaction.
        mock_get_summary.return_value.update_summary.return_value.to_prompt_text.return_value = (
            "summary"
        )

        response = client.post(
            "/api/v2/chat/stream",
            data={
                "userId": create_test_token("user_late", secret),
                "sessionId": "sess_late",
                "messageId": "msg_late",
                "timestamp": timezone.now().isoformat(),
                "text": "Stop me mid-guardrail",
            },
            format="json",
        )
        stream = response.streaming_content
        next(stream)  # start the agent

        assert (
            client.post(
                "/api/v2/chat/cancel",
                data={
                    "userId": create_test_token("user_late", secret),
                    "sessionId": "sess_late",
                    "messageId": "msg_late",
                },
                format="json",
            ).data["status"]
            == "cancelled"
        )
        cancel_done.set()

        body = b"".join(stream).decode()

        assert "event: cancelled" in body
        assert "event: message" not in body
        assert not ChatMessage.objects.filter(
            session_id="sess_late", role=ChatMessage.Role.ASSISTANT
        ).exists()
        assert not mock_get_summary.called

        user_msg = ChatMessage.objects.get(message_id="msg_late")
        assert user_msg.processing_state == ChatMessage.ProcessingState.CANCELLED
        assert user_msg.response_message is None


@pytest.mark.django_db
class TestStreamingCancelDuringBusyStream:
    """A stop must be noticed while the agent is actively emitting progress.

    Regression: the cancel flag used to be read only inside the ``queue.Empty``
    branch of the SSE loop. A working agent streams progress continuously, so
    the queue was never empty, the check was never reached, and the turn ran to
    completion — and cost — after the user had pressed stop.
    """

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.STREAM_CANCEL_POLL_SECONDS", 0.05)
    @patch("chat.V2.views.get_agent_service")
    def test_cancel_is_seen_while_progress_is_streaming(self, mock_get_agent, client, secret):
        observed = {"saw_cancel": False}
        acknowledged = threading.Event()

        async def chatty_send_message(*, should_cancel=None, on_progress=None, **kwargs):
            # Emits faster than the loop's poll interval, so the queue never
            # runs dry and the idle branch is never reached.
            for _ in range(4000):  # ~20s ceiling so a bug fails the test, not hangs it
                if on_progress:
                    on_progress(AgentProgressUpdate(type="status", text="Searching sources"))
                if should_cancel and should_cancel():
                    observed["saw_cancel"] = True
                    acknowledged.set()
                    raise TurnCancelled()
                await asyncio.sleep(0.005)
            return AgentResponse(content="Never reached", tool_calls=[], latency_ms=0)

        agent = MagicMock()
        agent.send_message = chatty_send_message
        mock_get_agent.return_value = agent

        response = client.post(
            "/api/v2/chat/stream",
            data={
                "userId": create_test_token("user_busy", secret),
                "sessionId": "sess_busy",
                "messageId": "msg_busy",
                "timestamp": timezone.now().isoformat(),
                "text": "Keep talking",
            },
            format="json",
        )
        stream = response.streaming_content

        # Pull the proxy-flush comment so the generator has started the agent.
        next(stream)

        cancel = client.post(
            "/api/v2/chat/cancel",
            data={
                "userId": create_test_token("user_busy", secret),
                "sessionId": "sess_busy",
                "messageId": "msg_busy",
            },
            format="json",
        )
        assert cancel.data["status"] == "cancelled"

        body = b"".join(stream).decode()

        assert "event: progress" in body, "the busy path this test exists for was never exercised"
        assert acknowledged.wait(2), "agent never observed the cancel flag"
        assert "event: cancelled" in body
        assert "event: message" not in body
        assert not ChatMessage.objects.filter(
            session_id="sess_busy", role=ChatMessage.Role.ASSISTANT
        ).exists()


@pytest.mark.django_db(transaction=True)
class TestStreamingCancelAfterClientDisconnect:
    """A stop still stops the agent when the browser hangs up immediately.

    The client aborts its read as soon as the cancel POST returns, which can be
    sooner than the stream loop's next poll. Since ``future.cancel()`` cannot
    interrupt a thread that is already running, the disconnect path has to relay
    the flag itself or the turn runs to completion unwatched.
    """

    @pytest.fixture
    def client(self):
        return APIClient()

    @pytest.fixture
    def secret(self):
        return "test-secret-key-for-tokens"

    @override_settings(CHATBOT_USER_TOKEN_SECRET="test-secret-key-for-tokens")
    @patch("chat.V2.views.get_agent_service")
    def test_agent_is_stopped_when_the_client_hangs_up(self, mock_get_agent, client, secret):
        started = threading.Event()
        saw_cancel = threading.Event()

        async def slow_send_message(*, should_cancel=None, **kwargs):
            started.set()
            for _ in range(400):  # ~20s ceiling so a bug fails the test, not hangs it
                if should_cancel and should_cancel():
                    saw_cancel.set()
                    raise TurnCancelled()
                await asyncio.sleep(0.05)
            return AgentResponse(content="Never reached", tool_calls=[], latency_ms=0)

        agent = MagicMock()
        agent.send_message = slow_send_message
        mock_get_agent.return_value = agent

        response = client.post(
            "/api/v2/chat/stream",
            data={
                "userId": create_test_token("user_hangup", secret),
                "sessionId": "sess_hangup",
                "messageId": "msg_hangup",
                "timestamp": timezone.now().isoformat(),
                "text": "Take your time",
            },
            format="json",
        )
        stream = response.streaming_content

        next(stream)
        assert started.wait(timeout=5), "agent thread never started"

        cancel = client.post(
            "/api/v2/chat/cancel",
            data={
                "userId": create_test_token("user_hangup", secret),
                "sessionId": "sess_hangup",
                "messageId": "msg_hangup",
            },
            format="json",
        )
        assert cancel.data["status"] == "cancelled"

        # Stands in for the browser hanging up: closing the underlying generator
        # raises GeneratorExit at the yield, exactly as a dropped socket does.
        # (Django 4.2 keeps the raw generator on the response as ``_iterator``;
        # ``streaming_content`` only hands back a map() wrapper around it.)
        response._iterator.close()

        assert saw_cancel.wait(timeout=10), "agent kept running after the client hung up"
        assert not ChatMessage.objects.filter(
            session_id="sess_hangup", role=ChatMessage.Role.ASSISTANT
        ).exists()
