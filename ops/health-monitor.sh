#!/usr/bin/env bash
# Alert when the API stops being healthy. Run every five minutes by
# vault-health.timer.
#
# This exists for one failure in particular: the Claude Code session expiring.
# Retrieval keeps working, the process stays up, systemd stays green, and
# every question fails. No container or process metric catches that. The
# health endpoint does, because it reports the generation backend.
set -euo pipefail

APP_DIR=/srv/vault
STATE="${APP_DIR}/shared/health-state"
HEALTH_URL="http://127.0.0.1:8000/api/health"

# Optional. Set VAULT_ALERT_WEBHOOK in .env.server to a Slack incoming webhook.
webhook="$(sed -n 's/^VAULT_ALERT_WEBHOOK=//p' "${APP_DIR}/.env.server" 2>/dev/null | head -1)"

body="$(curl -fsS --max-time 10 "${HEALTH_URL}" 2>/dev/null || echo '{}')"
status="$(printf '%s' "${body}" | jq -r '.status // "unreachable"')"
previous="$(cat "${STATE}" 2>/dev/null || echo unknown)"
printf '%s' "${status}" > "${STATE}"

[[ "${status}" == "${previous}" ]] && exit 0   # only alert on a transition

if [[ "${status}" == "ok" ]]; then
    message="The Vault recovered: /api/health is ok again."
    notification="The Vault is available again."
else
    detail="$(printf '%s' "${body}" | jq -c '{generation, retriever_loaded, graph_ready, frontend, startup_error}' 2>/dev/null || echo "{}")"
    message="The Vault is ${status}. ${detail}. Check: journalctl -u vault-api -n 50"
    notification="The Vault is temporarily unavailable. Please try again shortly."
fi

logger -t vault-health "${message}"
echo "${message}"

if [[ -n "${webhook}" ]]; then
    curl -fsS --max-time 10 -X POST -H 'content-type: application/json' \
        -d "$(jq -nc --arg t "${notification}" '{text: $t}')" "${webhook}" >/dev/null \
        || logger -t vault-health "webhook delivery failed"
fi
