#!/usr/bin/env bash
# One-time layout for the release-directory deployment. Idempotent.
#
#   sudo mkdir -p /srv/vault && sudo chown "$USER":"$USER" /srv/vault
#   git clone git@github.com:OmarElgaafary/The-Vault.git /srv/vault/repo
#   bash /srv/vault/repo/ops/bootstrap.sh
#
# Produces:
#   /srv/vault/repo/          the clone, only ever used to produce releases
#   /srv/vault/releases/<sha> one immutable export per deployed commit
#   /srv/vault/current        symlink to the live release
#   /srv/vault/shared/        state that must survive a deploy
#   /srv/vault/.env.server    secrets, 0600, never in a release
set -euo pipefail

APP_DIR=/srv/vault
SHARED="${APP_DIR}/shared"
SERVICE_SOURCE="${APP_DIR}/repo/ops/vault-api.service"
SERVICE_TARGET=/etc/systemd/system/vault-api.service

# install -d is equivalent to mkdir -p plus setting permissions.

install -d -m 755 "${APP_DIR}/releases"
install -d -m 755 "${SHARED}"
install -d -m 755 "${SHARED}/logs"
install -d -m 755 "${SHARED}/transfer"
install -d -m 700 "${SHARED}/backups"
install -d -m 700 "${SHARED}/huggingface"
install -d -m 700 "${SHARED}/cache"
install -d -m 700 "${SHARED}/config"
# Postgres's first-start schema, copied here from each release by deploy.sh.
install -d -m 755 "${SHARED}/init"

# The ingestion pipeline resolves these relative to its own source file, so
# each release symlinks them here. Without that, a deploy would orphan any
# document mid-ingestion and lose its lock.
for dir in scraped_pages chunked_pages embedded_pages ingested locks; do
    # Create each persistent ingestion working directory.
    install -d -m 755 "${SHARED}/ingestion/${dir}"
done

if [[ ! -f "${APP_DIR}/.env.server" ]]; then
    cp "${APP_DIR}/repo/.env.server.example" "${APP_DIR}/.env.server"
    chmod 600 "${APP_DIR}/.env.server"
    echo "Created ${APP_DIR}/.env.server. Fill in every CHANGE_ME before deploying."
fi

# Install but do not start the API unit. The first deploy creates `current`
# and starts it; enabling it here also makes subsequent reboots automatic.
[[ -f "${SERVICE_SOURCE}" ]] || {
    echo "Missing ${SERVICE_SOURCE}." >&2
    exit 1
}
sudo install -m 0644 "${SERVICE_SOURCE}" "${SERVICE_TARGET}"
sudo systemctl daemon-reload
sudo systemctl enable vault-api

echo "Layout ready under ${APP_DIR}."
