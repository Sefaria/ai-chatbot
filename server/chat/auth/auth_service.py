"""
Authentication service for user token authentication.
"""

import logging

from django.conf import settings

from ..sefaria_base_url import request_sefaria_base_url
from ..user_token_service import (
    UserTokenError,
    UserTokenExpiredError,
    decrypt_chatbot_user_identity,
)
from .actor import Actor
from .anonymous import anonymous_user_id

logger = logging.getLogger("chat")

# Placeholder value used only for local development; never accepted when DEBUG is off.
DEFAULT_TOKEN_SECRET = "secret"


def usable_token_secret() -> str | None:
    """Return the user-token secret, or None when it is unset or the dev default outside DEBUG."""
    secret = settings.CHATBOT_USER_TOKEN_SECRET
    if not secret or (secret == DEFAULT_TOKEN_SECRET and not settings.DEBUG):
        return None
    return secret


class AuthenticationError(Exception):
    """Base exception for authentication failures."""

    def __init__(self, message: str, error_code: str):
        super().__init__(message)
        self.error_code = error_code


class AuthenticationRequired(AuthenticationError):
    """Raised when no authentication credentials are provided."""

    def __init__(self):
        super().__init__("Authentication required", "auth_required")


class InvalidUserToken(AuthenticationError):
    """Raised when a user token is invalid."""

    def __init__(self, reason: str = "invalid"):
        super().__init__(f"Invalid user token: {reason}", "invalid_user_token")


class UserTokenExpired(AuthenticationError):
    """Raised when a user token is expired."""

    def __init__(self):
        super().__init__("User token expired", "user_token_expired")


def authenticate_request(
    request, body_data: dict | None = None, *, body_only: bool = False
) -> Actor:
    """
    Authenticate a request and return an Actor.

    Authentication is attempted in order:
    1. X-Api-Key header (for Anthropic-compatible endpoints)
    2. userId field in body_data (for streaming endpoint)
    3. anonId field in body_data, for a logged-out visitor

    Args:
        request: Django request object
        body_data: Optional dict containing userId or anonId
        body_only: Read the token only from body_data["userId"], never from the X-Api-Key
            header (the personalization settings endpoint)

    Returns:
        Actor with user_id set

    Raises:
        AuthenticationRequired: No credentials provided
        InvalidUserToken: User token is invalid
        UserTokenExpired: User token is expired
    """
    # Check X-Api-Key header first (for Anthropic-compatible endpoints)
    api_key_header = None if body_only else request.headers.get("X-Api-Key")
    if api_key_header:
        return _authenticate_user_token(api_key_header)

    # Fall back to userId in body (for streaming endpoint)
    if body_data and body_data.get("userId"):
        return _authenticate_user_token(body_data["userId"])

    # A logged-out visitor's anonId in body, accepted only from a Sefaria page this
    # deployment allows (CHATBOT_ALLOWED_SEFARIA_HOSTS, read from the request's Origin
    # by SefariaBaseUrlMiddleware): other sites can't use the assistant for their
    # visitors. A script can still send a Sefaria Origin.
    if body_data and body_data.get("anonId"):
        if request_sefaria_base_url() is None:
            raise AuthenticationRequired()
        return Actor(user_id=anonymous_user_id(body_data["anonId"]), is_anonymous=True)

    raise AuthenticationRequired()


def _authenticate_user_token(encrypted_token: str) -> Actor:
    """Decrypt a user token and return an Actor with user_id."""
    secret = usable_token_secret()
    if not secret:
        logger.error("CHATBOT_USER_TOKEN_SECRET is not configured or is the development default")
        raise InvalidUserToken("server configuration error")

    try:
        identity = decrypt_chatbot_user_identity(encrypted_token, secret)
    except UserTokenExpiredError as exc:
        raise UserTokenExpired() from exc
    except UserTokenError as exc:
        raise InvalidUserToken(str(exc)) from exc

    return Actor(
        user_id=identity.user_id,
        encrypted_token=encrypted_token,
        sefaria_user_id=identity.sefaria_user_id,
    )
