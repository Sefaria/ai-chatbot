"""scripts/serve.sh, with stand-ins for gunicorn and python that write down their calls."""

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest
from django.db.migrations.loader import MigrationLoader

SERVER = Path(__file__).parents[2]
STAND_IN = """#!/bin/sh
echo "$(basename "$0") $*" >> "$CALLS"
echo "mode=$DEEP_RESEARCH_MODE" >> "$CALLS"
echo "checks=$DEEP_RESEARCH_SHOW_CHECKS project=$DEEP_RESEARCH_BRAINTRUST_PROJECT" >> "$CALLS"
case "$*" in *migrate*) exit 0 ;; esac
trap 'trap "" TERM; echo "$(basename "$0") stopped" >> "$CALLS"; exit 0' TERM
while :; do sleep 0.05; done
"""


@pytest.fixture
def serve(tmp_path):
    calls = tmp_path / "calls"
    calls.touch()
    for name in ("gunicorn", "python"):
        (tmp_path / name).write_text(STAND_IN)
        (tmp_path / name).chmod(0o755)
    started = []

    def start(**env):
        env |= {"PATH": f"{tmp_path}:{os.environ['PATH']}", "CALLS": str(calls)}
        process = subprocess.Popen(
            ["sh", "scripts/serve.sh", "--timeout", "120"], cwd=SERVER, env=env
        )
        started.append(process)
        return process, calls

    yield start
    for process in started:
        process.kill()


def wait_for(calls, text):
    until = time.monotonic() + 5
    while text not in calls.read_text():
        assert time.monotonic() < until, calls.read_text()
        time.sleep(0.02)


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"DEEP_RESEARCH_MODE": "all"},
        {"COOLIFY_BRANCH": "main"},
        {"COOLIFY_BRANCH": "pull/3981/head"},
    ],
)
def test_only_the_web_server_anywhere_else(serve, env):
    process, calls = serve(**env)
    wait_for(calls, "gunicorn chatbot_server.wsgi")
    time.sleep(0.2)
    process.terminate()
    process.wait(timeout=5)

    assert "--threads 4 --timeout 120\n" in calls.read_text()
    assert "python" not in calls.read_text()
    assert f"mode={env.get('DEEP_RESEARCH_MODE', '')}\n" in calls.read_text()
    assert "checks= project=\n" in calls.read_text()


@pytest.mark.parametrize("branch", ["pull/398/head", '"pull/398/head"'])
def test_the_named_preview_also_runs_the_worker_and_stops_both(serve, branch):
    process, calls = serve(COOLIFY_BRANCH=branch)
    wait_for(calls, "gunicorn chatbot_server.wsgi")
    wait_for(calls, "python manage.py run_research_worker")
    time.sleep(0.2)
    process.send_signal(signal.SIGTERM)
    process.wait(timeout=5)

    lines = calls.read_text().splitlines()
    assert any(line.endswith("--threads 4 --timeout 120") for line in lines)
    assert "python manage.py migrate research --noinput" in lines
    assert "mode=all" in lines and "mode=" not in lines
    assert "checks=true project=Deep Research" in lines
    assert {"gunicorn stopped", "python stopped"} <= set(lines)


@pytest.mark.parametrize("setting", ["staff", " Staff "])
def test_the_wallet_setting_adds_a_second_worker_after_one_migration(serve, setting):
    process, calls = serve(COOLIFY_BRANCH="pull/398/head", DEEP_RESEARCH_WALLET=setting)
    wait_for(calls, "gunicorn chatbot_server.wsgi")
    wait_for(calls, "python manage.py run_research_worker\n")
    wait_for(calls, "python manage.py run_research_worker --wallet\n")
    time.sleep(0.2)
    process.send_signal(signal.SIGTERM)
    process.wait(timeout=5)

    lines = calls.read_text().splitlines()
    started = [line for line in lines if line.startswith("python manage.py")]
    assert started[0] == "python manage.py migrate research --noinput"
    assert sorted(started[1:]) == [
        "python manage.py run_research_worker",
        "python manage.py run_research_worker --wallet",
    ]
    assert lines.count("python stopped") == 2 and "gunicorn stopped" in lines


@pytest.mark.parametrize("setting", ["", "off", "all"])
def test_no_wallet_worker_without_the_staff_setting(serve, setting):
    process, calls = serve(COOLIFY_BRANCH="pull/398/head", DEEP_RESEARCH_WALLET=setting)
    wait_for(calls, "python manage.py run_research_worker")
    time.sleep(0.2)
    process.send_signal(signal.SIGTERM)
    process.wait(timeout=5)

    assert "--wallet" not in calls.read_text()


def test_research_migrations_pull_in_no_other_app():
    """`migrate research` runs on the database all previews share."""
    migrations = MigrationLoader(None).disk_migrations
    needed = {
        parent
        for (app, _), migration in migrations.items()
        if app == "research"
        for parent, _ in migration.dependencies
    }
    assert needed <= {"research"}
