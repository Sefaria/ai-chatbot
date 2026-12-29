"""HTTP client for the wiki's API (its contract is GET /v1/openapi.json)."""

from __future__ import annotations

import uuid
from typing import Any

import httpx

TIMEOUT_SECONDS = 20.0
MAX_REASON_CHARS = 500


class WikiError(Exception):
    """A failed wiki call. The message is written for the person using the tool."""


def _reason(response: httpx.Response) -> str:
    """The wiki's own ``error.message``, which names no content and no credential."""
    try:
        message = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return ""
    return message[:MAX_REASON_CHARS] if isinstance(message, str) else ""


class WikiClient:
    """Calls the wiki, as the person ``token`` names or, without one, as anyone."""

    def __init__(self, base_url: str, token: str | None = None):
        self._base_url = base_url
        self._headers = {"Accept": "application/json"}
        if token:
            self._headers["Authorization"] = f"Bearer {token}"

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self._call("GET", path, params=params, attempts=2)

    async def create(self, path: str, body: dict[str, Any]) -> Any:
        """A save. The key makes the one retry safe: the wiki saves once per key.

        A new key for every call, not one derived from the content: the wiki also replays
        refusals, so a derived key would repeat an old refusal after its cause was fixed.
        """
        key = {"Idempotency-Key": str(uuid.uuid4())}
        return await self._call("POST", path, json=body, headers=key, attempts=2)

    async def edit(self, path: str, body: dict[str, Any]) -> Any:
        return await self._call("PATCH", path, json=body)

    async def delete(self, path: str, params: dict[str, Any] | None = None) -> None:
        await self._call("DELETE", path, params=params)

    async def _call(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        attempts: int = 1,
        **kwargs: Any,
    ) -> Any:
        # follow_redirects=False: the person's token goes to the configured origin only.
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
            for attempt in range(1, attempts + 1):
                try:
                    response = await client.request(
                        method,
                        f"{self._base_url}{path}",
                        headers={**self._headers, **(headers or {})},
                        **kwargs,
                    )
                    break
                except httpx.TransportError as exc:
                    if attempt < attempts:
                        continue
                    if method == "GET":
                        raise WikiError("The wiki did not answer. Try again in a minute.") from exc
                    raise WikiError(
                        "The wiki did not answer, so this change may or may not have been made. "
                        "Read the item or list again before retrying."
                    ) from exc
        return self._answer(response)

    @staticmethod
    def _answer(response: httpx.Response) -> Any:
        status = response.status_code
        if status == 204:
            return None
        if response.is_success:
            try:
                return response.json()
            except ValueError as exc:
                raise WikiError("The wiki's answer could not be read.") from exc
        reason = _reason(response)
        if status == 404:
            raise WikiError("The wiki has no such item, or it is not yours to see.")
        if status in (400, 409, 413, 422) and reason:
            raise WikiError(f"The wiki refused this: {reason}")
        if status in (401, 403):
            raise WikiError("The wiki did not accept this sign-in for this action.")
        raise WikiError(f"The wiki could not do this now (HTTP {status}). Try again in a minute.")
