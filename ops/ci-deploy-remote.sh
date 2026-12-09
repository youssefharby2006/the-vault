#!/usr/bin/env bash
# Sent over SSH by ci_deploy.py. Check/status are read-only; start is main-only.
set -euo pipefail
operation="${1:-}"
sha="${2:-}"
[[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { echo 'Invalid deployment SHA' >&2; exit 1; }
case "$operation" in check|start|status) ;; *) exit 1 ;; esac
repo=/srv/vault/repo
shared=/srv/vault/shared
current=/srv/vault/current
unit="vault-deploy-${sha}.service"

result() { printf 'VAULT_RESULT=%s\n' "$1"; }
healthy() {
    curl -fsS --max-time 20 http://127.0.0.1:8000/api/health |
        jq -e '.status == "ok" and .frontend != false' >/dev/null
}
unit_state() {
    local state
    # systemctl may exit nonzero for a unit that has never been created.
    if state="$(systemctl show "$unit" -p LoadState -p ActiveState -p SubState -p ExecMainStatus)"; then
        printf '%s\n' "$state"
    elif grep -qx 'LoadState=not-found' <<< "$state"; then
        printf '%s\n' "$state"
    else
        return 1
    fi
}
report_unit() {
    local state
    state="$(unit_state)"
    if grep -qx 'LoadState=not-found' <<< "$state"; then
        echo 'Deployment unit is missing; a VM reboot may have interrupted it.' >&2
        result failed
    elif grep -Eq '^ActiveState=(activating|deactivating|reloading)$|^SubState=running$' <<< "$state"; then
        result running
    elif grep -qx 'ActiveState=active' <<< "$state" &&
         grep -qx 'SubState=exited' <<< "$state" &&
         grep -qx 'ExecMainStatus=0' <<< "$state" &&
         [[ "$(readlink -f "$current")" == "/srv/vault/releases/$sha" ]] && healthy; then
        result deployed
    else
        echo "Inspect: sudo journalctl -u $unit --no-pager" >&2
        result failed
    fi
}

if [[ "$operation" == status ]]; then
    report_unit
    exit 0
fi

[[ "$(id -un)" == vault ]] || { echo 'Deployment requires the vault user' >&2; exit 1; }
cd "$repo"
for tool in git uv npm auto-embed docker curl jq flock systemctl systemd-run timeout; do
    command -v "$tool" >/dev/null || { echo "Missing tool in login shell: $tool" >&2; exit 1; }
done
docker compose version >/dev/null
sudo -n -l >/dev/null
[[ -r /srv/vault/.env.server ]] || { echo 'Server environment is not readable' >&2; exit 1; }
[[ -w "$shared" ]] || { echo 'Shared directory is not writable' >&2; exit 1; }
[[ -z "$(git status --porcelain)" ]] || { echo 'VM checkout is dirty; preserve and resolve its changes first' >&2; exit 1; }
[[ "$(git branch --show-current)" == main ]] || { echo 'Switch the VM checkout to main before enabling CI deployment' >&2; exit 1; }
systemctl is-enabled --quiet vault-api

if [[ "$operation" == check ]]; then
    # This checks Git access without updating refs or modifying the checkout.
    GIT_TERMINAL_PROMPT=0 timeout 60 git ls-remote --exit-code origin refs/heads/main >/dev/null
    healthy
    result checked
    exit 0
fi

# Serialize checkout updates and unit creation across overlapping runners.
exec 8>"$shared/ci-deploy.lock"
if ! flock -n 8; then result deferred; exit 0; fi
state="$(unit_state)"
if ! grep -qx 'LoadState=not-found' <<< "$state"; then
    report_unit
    exit 0
fi
if systemctl list-units --all --plain --no-legend 'vault-deploy-*.service' |
    awk '$3 == "activating" || $3 == "deactivating" || $4 == "running" { found=1 } END { exit !found }'; then
    result deferred
    exit 0
fi
# A manual deploy holds this lock. Probe without retaining it in the new unit.
exec 9>"$shared/deploy.lock"
if ! flock -n 9; then result deferred; exit 0; fi

export GIT_TERMINAL_PROMPT=0
timeout 60 git fetch --prune origin +refs/heads/main:refs/remotes/origin/main
if [[ "$(git rev-parse origin/main)" != "$sha" ]]; then
    result superseded
    exit 0
fi
git merge --ff-only "$sha"
[[ "$(git rev-parse HEAD)" == "$sha" ]] || { echo 'VM main contains local commits; refusing deployment' >&2; exit 1; }
if [[ "$(readlink -f "$current")" == "/srv/vault/releases/$sha" ]]; then
    if healthy; then result already_deployed; else result failed; fi
    exit 0
fi

# Release the manual-deploy lock; deploy.sh acquires it for the whole release.
flock -u 9
exec 9>&-
# Journal output belongs to the VM, not an SSH pipe. The process survives a
# disconnected runner. A timeout sends TERM and leaves time for rollback.
sudo -n systemd-run --quiet --no-block --unit="$unit" \
    --uid=vault --gid=vault --working-directory="$repo" \
    --property=Type=oneshot --property=RemainAfterExit=yes \
    --property=TimeoutStartSec=60min --property=TimeoutStopSec=45min \
    --property=KillMode=mixed \
    /bin/bash -lc "exec bash /srv/vault/repo/ops/deploy.sh $sha"
result running
