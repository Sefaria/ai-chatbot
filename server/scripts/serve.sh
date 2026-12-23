#!/bin/sh
# The image's entrypoint: the web server, and nothing else unless this is PREVIEW_PR's preview.
#
# Other Coolify previews are a single container that never migrates and has no worker. In the
# preview of this one pull request deep research is on for everyone signed in, its tables are
# migrated, and the worker runs beside the web server. One only: previews share their database, and each
# worker would take the others' runs. Production runs the worker as a process of its own.
PREVIEW_PR=398

web() {
    exec gunicorn chatbot_server.wsgi:application --bind 0.0.0.0:8080 --worker-class gthread --threads 4 "$@"
}

# Coolify names the branch of a preview pull/<number>/head, sometimes in quotes.
branch=$(printf %s "$COOLIFY_BRANCH" | tr -d "\"'")
[ "$branch" = "pull/$PREVIEW_PR/head" ] || web "$@"

export DEEP_RESEARCH_MODE="${DEEP_RESEARCH_MODE:-all}"
# The lead model is each person's choice here, Opus unless they choose otherwise.
export DEEP_RESEARCH_MODEL_CHOICES="${DEEP_RESEARCH_MODEL_CHOICES:-claude-opus-5-6,claude-sonnet-5-6}"
export DEEP_RESEARCH_MODEL="${DEEP_RESEARCH_MODEL:-claude-opus-5-6}"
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

# Only the research app's own tables: other previews use this database.
worker() {
    stopping=
    child=
    trap 'stopping=1; [ -z "$child" ] || kill -TERM "$child" 2>/dev/null' TERM
    while [ -z "$stopping" ]; do
        if python manage.py migrate research --noinput && [ -z "$stopping" ]; then
            python manage.py run_research_worker &
            child=$!
            wait_for "$child" # after a signal too, so that it can give its run back
        fi
        [ -n "$stopping" ] && break
        echo "research worker ended; starting it again in 10 seconds"
        sleep 10 &
        child=$!
        wait "$child"
    done
}

echo "research worker: on, for the preview of pull request $PREVIEW_PR, mode $DEEP_RESEARCH_MODE"
web "$@" &
web_pid=$!
worker &
worker_pid=$!
trap 'kill -TERM "$web_pid" "$worker_pid" 2>/dev/null' TERM INT
wait_for "$web_pid"
status=$?
# Without the web server the container ends, so that it is restarted.
kill -TERM "$worker_pid" 2>/dev/null
wait_for "$worker_pid"
exit "$status"
