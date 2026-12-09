#!/usr/bin/env bash
# The full ClickUp ingest on the VM, in a tmux session that outlives SSH.
#
#   ops/clickup_ingest.sh start      start, or resume, the full ingest and watch it
#   ops/clickup_ingest.sh attach     watch a running ingest again (Ctrl-b d to leave it)
#   ops/clickup_ingest.sh status     how far it got, from the checkpoint, from any shell
#   ops/clickup_ingest.sh stop       ask it to stop after the current document
#   ops/clickup_ingest.sh log        follow the detailed log
#   ops/clickup_ingest.sh restart    discard the checkpoint and start over
#
# Extra arguments after `start` go to `python -m src.clickup --full`, for
# example `start --max-ingests 50` for a small first batch.
#
# Stopping, a dropped connection, a reboot or a crash all lose at most the
# task in flight: `start` again resumes from the checkpoint. Everything is
# hash-compared before it is written, so a resumed run never duplicates.
set -euo pipefail

SESSION=clickup-ingest
ENV_FILE=${VAULT_ENV_FILE:-/srv/vault/.env.server}
BACKEND=${VAULT_BACKEND_DIR:-/srv/vault/current/backend}
PYTHON=${VAULT_PYTHON:-/srv/vault/current/backend/.venv/bin/python}
CHECKPOINT_DEFAULT=/srv/vault/shared/clickup-full-ingest.json

die() { echo "clickup_ingest: $*" >&2; exit 1; }

# The env file is systemd's format: KEY=value, unquoted, values may hold
# spaces ("Admin,Imported from Spreadsheet"). `source` would run the words
# after a space as a command, so it is read line by line instead. Later lines
# win, as they do for systemd. Values are never printed.
load_env() {
    [ -r "$ENV_FILE" ] || die "cannot read $ENV_FILE"
    while IFS= read -r line || [ -n "$line" ]; do
        line=${line%$'\r'}                                  # a file saved on Windows
        line=${line#"${line%%[![:space:]]*}"}               # leading whitespace
        case "$line" in ''|'#'*) continue ;; esac
        key=${line%%=*}
        key=${key#export }
        [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
        value=${line#*=}
        value=${value%"${value##*[![:space:]]}"}            # trailing whitespace
        # One matching pair of surrounding quotes, as systemd strips them.
        if [[ ${#value} -ge 2 && ( ( $value == \"*\" ) || ( $value == \'*\' ) ) ]]; then
            value=${value:1:${#value}-2}
        fi
        export "$key=$value"
    done < "$ENV_FILE"
    export CLICKUP_CHECKPOINT_FILE=${CLICKUP_CHECKPOINT_FILE:-$CHECKPOINT_DEFAULT}
}

clickup() {
    cd "$BACKEND" && "$PYTHON" -m src.clickup "$@"
}

warn_if_poller_on() {
    # The API's own poller would work the same tasks at the same time. The
    # document locks keep that safe, but it doubles the gateway traffic.
    if [ "${CLICKUP_SYNC_ENABLED:-0}" = "1" ] && systemctl is-active --quiet vault-api.service; then
        echo "note: CLICKUP_SYNC_ENABLED=1 and vault-api is running, so its poller"
        echo "      works alongside this ingest. Safe, but slower; consider setting it"
        echo "      to 0 and restarting vault-api until the first ingest is done."
    fi
}

start() {
    command -v tmux >/dev/null || die "tmux is not installed"
    if tmux has-session -t "$SESSION" 2>/dev/null; then
        echo "An ingest is already running. Attaching (Ctrl-b d to leave it running)."
        exec tmux attach -t "$SESSION"
    fi
    load_env
    warn_if_poller_on
    [ -x "$PYTHON" ] || die "no python at $PYTHON"
    [ -f "$BACKEND/src/clickup/progress.py" ] \
        || die "$BACKEND has no clickup/progress.py: that code predates the resumable ingest"
    echo "Code: $BACKEND ($(git -C "$BACKEND" log -1 --format='%h %s' 2>/dev/null || echo 'not a git checkout'))"
    echo "Checkpoint: $CLICKUP_CHECKPOINT_FILE"
    script=$(readlink -f "$0")
    # Passed explicitly: a tmux server that is already running starts new
    # sessions with its own environment, not this shell's, so an override
    # such as VAULT_BACKEND_DIR (testing a branch checkout) would be lost and
    # the session would quietly run the deployed code instead. None of these
    # are secrets.
    inner=$(printf '%q ' env \
        "VAULT_ENV_FILE=$ENV_FILE" \
        "VAULT_BACKEND_DIR=$BACKEND" \
        "VAULT_PYTHON=$PYTHON" \
        "CLICKUP_CHECKPOINT_FILE=$CLICKUP_CHECKPOINT_FILE" \
        bash "$script" __inner "$@")
    # The session re-reads the env file itself, so no secret passes on a
    # command line where `ps` would show it. It stays open after the run so
    # the final summary can be read.
    tmux new-session -d -s "$SESSION" \
        "$inner; echo; read -r -p 'Ingest ended. Press Enter to close. ' _"
    echo "Started in tmux session '$SESSION'. Attaching; Ctrl-b d leaves it running."
    exec tmux attach -t "$SESSION"
}

case "${1:-}" in
    start) shift; start "$@" ;;
    restart)
        shift
        # `start` attaches to a session that exists, which would skip the
        # restart silently. A finished run waits at "Press Enter to close".
        if tmux has-session -t "$SESSION" 2>/dev/null; then
            die "a session '$SESSION' exists. Attach and close it (Enter) or stop it first, then restart."
        fi
        start --restart "$@"
        ;;
    __inner) shift; load_env; clickup --full "$@" ;;
    attach) exec tmux attach -t "$SESSION" ;;
    status) load_env; clickup --status ;;
    stop)
        tmux has-session -t "$SESSION" 2>/dev/null || die "no ingest is running"
        tmux send-keys -t "$SESSION" C-c
        echo "Asked it to stop after the current document. 'start' resumes it."
        ;;
    log) load_env; exec tail -f "${CLICKUP_CHECKPOINT_FILE%.json}.log" ;;
    *) sed -n '2,15p' "$0"; exit 2 ;;
esac
