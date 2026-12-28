#!/bin/sh
# The image's entrypoint: the web server, and nothing else unless this is PREVIEW_PR's preview.
#
# Other Coolify previews are a single container that never migrates and has no worker. In the
# preview of this one pull request deep research is on for everyone signed in, its tables are
# migrated, and the worker runs beside the web server. One only: previews share their database, and each
# worker would take the others' runs. Production runs the worker as a process of its own.
#
# With DEEP_RESEARCH_WALLET=staff a second worker runs there too, for the runs on the person's own
# AI account, so that one that waits for its page holds up no other research.
PREVIEW_PR=398

web() {
    exec gunicorn chatbot_server.wsgi:application --bind 0.0.0.0:8080 --worker-class gthread --threads 4 "$@"
}

# Coolify names the branch of a preview pull/<number>/head, sometimes in quotes.
branch=$(printf %s "$COOLIFY_BRANCH" | tr -d "\"'")
[ "$branch" = "pull/$PREVIEW_PR/head" ] || web "$@"

export DEEP_RESEARCH_MODE="${DEEP_RESEARCH_MODE:-all}"
# What the worker finds of search by meaning, shown to whoever may research.
export DEEP_RESEARCH_SHOW_CHECKS="${DEEP_RESEARCH_SHOW_CHECKS:-true}"
# Each run is recorded for analysis (research/record.py). Set it to nothing to stop that.
export DEEP_RESEARCH_BRAINTRUST_PROJECT="${DEEP_RESEARCH_BRAINTRUST_PROJECT-Deep Research}"

# Wait until a process has ended: a signal that arrives meanwhile cuts a plain wait short.
wait_for() {
    wait "$1"
    ended=$?
    while kill -0 "$1" 2>/dev/null; do
        wait "$1"
        ended=$?
    done
    return "$ended"
}

# Run a command so that a TERM reaches it, and wait until it has ended: it gives its run back.
run() {
    [ -n "$stopping" ] && return
    "$@" &
    child=$!
    wait_for "$child"
}

# Keep one worker running; --wallet: the one for runs on the person's own account.
worker() {
    stopping=
    child=
    trap 'stopping=1; [ -z "$child" ] || kill -TERM "$child" 2>/dev/null' TERM
    while [ -z "$stopping" ]; do
        run python manage.py run_research_worker "$@"
        [ -n "$stopping" ] && break
        echo "research worker $* ended; starting it again in 10 seconds"
        run sleep 10
    done
}

# The tables first, once, and then the workers.
workers() {
    stopping=
    child=
    started=
    trap 'stopping=1; [ -z "$child$started" ] || kill -TERM $child $started 2>/dev/null' TERM
    # Only the research app's own tables: other previews use this database.
    until [ -n "$stopping" ] || run python manage.py migrate research --noinput; do
        echo "research migration failed; trying again in 10 seconds"
        run sleep 10
    done
    child=
    [ -n "$stopping" ] && return
    worker &
    started=$!
    # As the settings read it
    if [ "$(printf %s "$DEEP_RESEARCH_WALLET" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" = staff ]; then
        worker --wallet &
        started="$started $!"
    fi
    for pid in $started; do
        wait_for "$pid"
    done
}

echo "research worker: on, for the preview of pull request $PREVIEW_PR, mode $DEEP_RESEARCH_MODE"
web "$@" &
web_pid=$!
workers &
worker_pid=$!
trap 'kill -TERM "$web_pid" "$worker_pid" 2>/dev/null' TERM INT
wait_for "$web_pid"
status=$?
# Without the web server the container ends, so that it is restarted.
kill -TERM "$worker_pid" 2>/dev/null
wait_for "$worker_pid"
exit "$status"
