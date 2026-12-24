"""Real shapes of Sefaria text answers, and a backend that reads them without the network."""

import json
from pathlib import Path
from urllib.parse import unquote

import httpx

from chat.V2.agent.sefaria_client import SefariaClient
from research.backends.sefaria import SefariaBackend

FIXTURES = Path(__file__).parent / "fixtures" / "sefaria"
BASE_URL = "https://www.sefaria.org"
FILES = {
    "Genesis 1:1": "segment",
    "Berakhot 2a": "section",
    "Genesis 1:31-2:2": "spanning",
}


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def http_error(status: int, body: dict) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", BASE_URL)
    response = httpx.Response(status, json=body, request=request)
    return httpx.HTTPStatusError("error", request=request, response=response)


def backend(answers: dict | None = None):
    """A backend whose client answers from fixtures. Returns it and the requests made."""
    client = SefariaClient(base_url=BASE_URL, api_key=None)
    requests = []

    async def get_json(endpoint, params=None, headers=None):
        requests.append((endpoint, params))
        endpoint = unquote(endpoint)
        if endpoint in (answers or {}):
            return answers[endpoint]
        ref = endpoint.removeprefix("api/v3/texts/")
        if ref in FILES:
            return fixture(FILES[ref])
        raise http_error(404, {"error": f"Could not find title in reference: {ref}"})

    client._get_json = get_json
    return SefariaBackend(client=client), requests
