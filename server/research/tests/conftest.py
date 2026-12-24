import json
from decimal import Decimal

import httpx
import pytest

from research import record
from research.tests.helpers import SECRET, STAFF_ID

BRAINTRUST_KEY = "a-braintrust-test-key"


@pytest.fixture
def research_on(settings):
    """Staff mode with one staff member, and the default limits whatever the environment says."""
    settings.CHATBOT_USER_TOKEN_SECRET = SECRET
    settings.DEEP_RESEARCH_MODE = "staff"
    settings.DEEP_RESEARCH_STAFF_USER_IDS = [STAFF_ID]
    settings.DEEP_RESEARCH_MAX_SECONDS = 480
    settings.DEEP_RESEARCH_USUAL_MINUTES = (3, 8)
    settings.DEEP_RESEARCH_MAX_TOOL_CALLS = 40
    settings.DEEP_RESEARCH_MAX_COST_USD = Decimal("2")
    settings.DEEP_RESEARCH_RUNS_PER_USER_PER_DAY = 3
    settings.DEEP_RESEARCH_SITE_COST_PER_DAY_USD = Decimal("50")
    settings.DEEP_RESEARCH_MAX_ACTIVE_RUNS = 2
    settings.DEEP_RESEARCH_MODEL_CHOICES = []  # test_lead_model.py has the choice of a model
    return settings


class CategoryLookups:
    """Stands in for Sefaria when a book's category is asked: no test reaches the network."""

    def __init__(self):
        self.requests = []  # (base URL, endpoint, params)

    async def answer(self):
        return {"primary_category": "Talmud"}


@pytest.fixture(autouse=True)
def no_review_needed(monkeypatch):
    """A test hands in a report without reviewing it; test_depth*.py asks for the review."""
    monkeypatch.setattr("research.agent.ResearchAgent.review_required", False)


@pytest.fixture(autouse=True)
def category_lookups(monkeypatch):
    lookups = CategoryLookups()

    class Client:
        def __init__(self, base_url=None, timeout=None):
            self.base_url = base_url

        async def _get_json(self, endpoint, params=None):
            lookups.requests.append((self.base_url, endpoint, params))
            return await lookups.answer()

        async def close(self):
            pass

    monkeypatch.setattr("research.category.SefariaClient", Client)
    return lookups


class SefariaStub:
    """Stands in for Sefaria's own tools: no test reaches the network. A test sets what each
    answers: a value, an exception to raise, or an async function."""

    def __init__(self):
        self.calls = []  # (method, args)
        self.base_urls = []
        self.meaning = {"results": []}  # or an HTTP status, as a number
        self.topics = []
        self.topic_page = {}
        self.entries = []
        self.names = {}  # what api/name answers
        self.key = ""  # sent as x-api-key, as the real client attaches it

    async def answer(self, method, value, *args):
        self.calls.append((method, args))
        if isinstance(value, BaseException):
            raise value
        return await value() if callable(value) else value

    def asked(self, method):
        return [args for name, args in self.calls if name == method]


@pytest.fixture(autouse=True)
def sefaria_tools(monkeypatch):
    stub = SefariaStub()

    class Client:
        def __init__(self, base_url=None, timeout=None):
            stub.base_urls.append(base_url)
            self.base_url = base_url or "https://www.sefaria.org"

        async def _get_client(self):
            async def handle(request):
                body = json.loads(request.content)
                url = str(request.url)
                if stub.key:
                    request.headers["x-api-key"] = stub.key
                value = await stub.answer("semantic_search", stub.meaning, url, body)
                if isinstance(value, int):
                    return httpx.Response(value, json={"error": "no"})
                return httpx.Response(200, json=value)

            return httpx.AsyncClient(transport=httpx.MockTransport(handle))

        async def search_topics(self, query, limit=5, pool=None):
            return await stub.answer("search_topics", stub.topics, query, pool)

        async def _get_json(self, endpoint, params=None):
            return await stub.answer("get_json", stub.topic_page, endpoint, params)

        async def clarify_name_argument(self, name, limit=None, type_filter=None):
            return await stub.answer("clarify_name", stub.names, name, type_filter)

        async def search_in_dictionaries(self, query, with_he_ref=False):
            return await stub.answer("search_in_dictionaries", stub.entries, query)

        async def close(self):
            pass

    monkeypatch.setattr("research.search.SefariaClient", Client)
    return stub


class Braintrust:
    def __init__(self):
        self.requests, self.events, self.status = [], [], 200

    def __call__(self, request):
        self.requests.append(request)
        body = json.loads(request.content)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "no"})
        if request.url.path == "/v1/project":
            return httpx.Response(200, json={"id": "p1", "name": body["name"]})
        self.events += body["events"]
        return httpx.Response(200, json={"row_ids": [e["id"] for e in body["events"]]})

    @property
    def roots(self):
        """The root spans sent; their children are test_trace.py's."""
        return [e for e in self.events if "span_parents" not in e and "_object_delete" not in e]


@pytest.fixture
def braintrust(monkeypatch):
    fake = Braintrust()
    monkeypatch.setattr(record, "TRANSPORT", httpx.MockTransport(fake))
    monkeypatch.setenv("BRAINTRUST_API_KEY", BRAINTRUST_KEY)
    return fake


@pytest.fixture
def recording(research_on, braintrust):
    research_on.BRAINTRUST_LOGGING_ENABLED = True
    research_on.DEEP_RESEARCH_BRAINTRUST_PROJECT = "Deep Research"
    research_on.APP_COMMIT = "abc123"
    return research_on
