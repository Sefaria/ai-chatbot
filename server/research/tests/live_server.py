"""The real server and workers for the browser tests, e2e/research-live-server.spec.js and
e2e/research-wallet-live.spec.js.

The model is scripted (RESEARCH_LOOP=scripted), and the Sefaria and guardrail calls are
replaced at their clients, so nothing leaves the machine. From server/:

    python -m research.tests.live_server create|serve PORT|worker|wallet-worker|state|script|drop

DB_NAME names a database of its own: `create` makes it and `drop` removes it. `create`
prints the user token, and exits 3 when there is no Postgres to use. The person of that token
is staff, so may research on their own account; `wallet-worker` takes those runs. `state` prints
what the database holds of the runs and their turns, and `script` the research steps, which the
pretend wallet of a test answers with.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

NO_POSTGRES = 3
FIXTURES = Path(__file__).parent / "fixtures" / "sefaria"
QUOTE = "מאימתי קורין את שמע בערבין"
_CLAIM = {
    "kind": "claim",
    "text": "The Mishnah records more than one view of the latest time.",
    "refs": ["Berakhot 2a"],
}
_FINDING = {"heading": "The time", "items": [_CLAIM]}
_PLAN = [
    {"title": title, "points": ["What the Mishnah says", "Who differs"]}
    for title in ("When the evening Shema is said", "How late it may be said", "Where they differ")
]
_TITLE = "The time for the evening Shema"
SCRIPT = {
    "plan": [
        {
            "tool": "submit_plan",
            "input": {
                "language": "en",
                "title": _TITLE,
                "plan": _PLAN,
                "report": ["a comparison of views", "the central passages"],
            },
        }
    ],
    "research": [
        {"tool": "find", "input": {"query": "evening Shema"}},
        {"tool": "read", "input": {"ref": "Berakhot 2a"}},
        {"tool": "note", "input": _FINDING},
        {"tool": "review", "input": {"lines": [], "not_looked_for": []}},
        {"sleep": 6},  # long enough to watch the steps, or to press Stop
        {
            "tool": "submit_report",
            "input": {
                "title": _TITLE,
                "short_answer": [_CLAIM],
                "findings": [
                    {
                        "heading": "The words",
                        "items": [{"kind": "quote", "text": QUOTE, "ref": "Berakhot 2a:1"}],
                    }
                ],
            },
        },
    ],
}
SEFARIA_ID = "1001"
SECRET = "test-secret-key-for-tokens"  # as research.tests.helpers.SECRET, for its token()


def script_path() -> Path:
    return Path(tempfile.gettempdir()) / f"{os.environ['DB_NAME']}.json"


def configure() -> None:
    """Fixed settings, whatever a local .env says. The database comes from the environment."""
    script = script_path()
    script.write_text(json.dumps(SCRIPT), encoding="utf-8")
    os.environ.update(
        DJANGO_SETTINGS_MODULE="chatbot_server.settings",
        DJANGO_DEBUG="True",
        DEEP_RESEARCH_MODE="all",
        DEEP_RESEARCH_WALLET="staff",
        DEEP_RESEARCH_STAFF_USER_IDS=SEFARIA_ID,
        DEEP_RESEARCH_WALLET_PAGE_WAIT_SECONDS=os.environ.get("LIVE_PAGE_WAIT_SECONDS", "300"),
        RESEARCH_LOOP="scripted",
        DEEP_RESEARCH_BACKEND="sefaria",  # its client is what is stubbed below
        RESEARCH_SCRIPT=str(script),
        DEEP_RESEARCH_RUNS_PER_USER_PER_DAY="100",
        CHATBOT_USER_TOKEN_SECRET=SECRET,
        ANTHROPIC_API_KEY="",
        BRAINTRUST_API_KEY="",
        BRAINTRUST_LOGGING_ENABLED="false",
        SEFARIA_API_KEY="",
        SEFARIA_API_BASE_URL="https://www.sefaria.org",
    )


def database(command: str) -> None:
    """CREATE or DROP the test's database, from the server's maintenance database."""
    import psycopg2

    try:
        connection = psycopg2.connect(
            dbname="postgres",
            connect_timeout=5,
            **{key: os.environ[f"DB_{key.upper()}"] for key in ("user", "password")},
            host=os.environ["DB_HOST"],
            port=os.environ["DB_PORT"],
        )
    except psycopg2.OperationalError as error:
        print(f"No Postgres: {error}", file=sys.stderr)
        sys.exit(NO_POSTGRES)
    connection.autocommit = True
    name = os.environ["DB_NAME"]
    with connection.cursor() as cursor:
        cursor.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        if command == "create":
            cursor.execute(f'CREATE DATABASE "{name}"')
    connection.close()


def stub_outside_calls() -> None:
    """A small library from the fixtures, and a guardrail that allows everything."""
    from chat.V2.agent import guardrail_gate
    from chat.V2.agent.sefaria_client import SefariaClient
    from chat.V2.guardrail.guardrail_service import GuardrailResult

    passage = json.loads((FIXTURES / "section.json").read_text(encoding="utf-8"))

    async def get_json(self, endpoint, params=None, headers=None):
        return passage

    async def text_search(self, query, filters=None, size=10):
        return [{"ref": "Berakhot 2a", "text_snippet": "From when"}]

    async def no_network(self):
        raise RuntimeError("The live test reaches no outside service")

    SefariaClient._get_json = get_json
    SefariaClient.text_search = text_search
    SefariaClient._get_client = no_network

    class Allow:
        def check_message(self, text):
            return GuardrailResult(allowed=True)

    guardrail_gate.get_guardrail_service = Allow


def state() -> dict:
    from research.models import ResearchRelayTurn, ResearchRun

    runs = ResearchRun.objects.order_by("created_at")
    fields = ("provider", "status", "stop_reason", "sources_read")
    return {"turns": ResearchRelayTurn.objects.count(), "runs": list(runs.values(*fields))}


def main(command: str, port: str = "") -> None:
    if command == "script":
        print(json.dumps([step for step in SCRIPT["research"] if "tool" in step]))
        return

    if command in ("create", "drop"):
        database(command)
    if command == "drop":
        script_path().unlink(missing_ok=True)
        return
    configure()

    import django
    from django.core.management import call_command

    django.setup()
    if command == "create":
        from research.tests.helpers import token

        call_command("migrate", verbosity=0)
        print(token(SEFARIA_ID))
        return
    if command == "state":
        print(json.dumps(state()))
        return
    stub_outside_calls()
    if command == "serve":
        call_command("runserver", f"127.0.0.1:{port}", use_reloader=False)
    else:
        call_command("run_research_worker", wallet=command == "wallet-worker")


if __name__ == "__main__":
    main(*sys.argv[1:])
