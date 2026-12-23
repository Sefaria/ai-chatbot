#!/bin/sh
# The image's entrypoint: the web server, and nothing else unless this is one PR's preview.
#
# A Coolify preview is a single container, so deep research has no worker there. With
# DEEP_RESEARCH_PREVIEW_PR=<number>, the preview of that pull request, and no other
# deployment, also runs the worker beside the web server. Previews share their variables and
# their database, hence the number. Production runs the worker as a process of its own.

web() {
    exec gunicorn chatbot_server.wsgi:application --bind 0.0.0.0:8080 --worker-class gthread --threads 4
}

pr="$DEEP_RESEARCH_PREVIEW_PR"
[ -n "$pr" ] || web

# Coolify names the branch of a preview pull/<number>/head, sometimes in quotes.
branch=$(printf %s "$COOLIFY_BRANCH" | tr -d "\"'")
if [ "$branch" != "pull/$pr/head" ]; then
    echo "research worker not started: DEEP_RESEARCH_PREVIEW_PR=$pr, COOLIFY_BRANCH=$branch"
    web
fi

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

# Previews never migrate. Only the research app's own tables: other previews use this database.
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

echo "research worker: on, for the preview of pull request $pr"
web &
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
