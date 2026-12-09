#!/usr/bin/env bash
# Nightly logical backup of the Vault database. Run by vault-backup.timer.
# pg_dump runs inside the container so its version always matches the server.
# Lives in shared/, so backups survive every deploy and every prune.
set -euo pipefail

APP_DIR=/srv/vault
BACKUP_DIR="${APP_DIR}/shared/backups"
RETAIN_DAYS=14
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
output="${BACKUP_DIR}/vault-${stamp}.dump"
restore_db="vault_restore_check_${stamp//[^0-9]/}"
db_user="$(sed -n 's/^POSTGRES_USER=//p' "${APP_DIR}/.env.server" | head -1)"

COMPOSE=(docker compose --env-file "${APP_DIR}/.env.server"
         -f "${APP_DIR}/current/compose.server.yml")

install -d -m 700 "${BACKUP_DIR}"

# Create PostgreSQL database backup
"${COMPOSE[@]}" exec -T postgres \
    sh -ec 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom' \
    > "${output}"

# A truncated dump is worse than no dump, because it looks like a backup.
# Omit the filename to read stdin directly. Reopening /dev/stdin through Docker
# exec can report a false end-of-file for a valid archive.
# Keep stderr visible so a real archive or Docker failure is diagnosable.
if ! "${COMPOSE[@]}" exec -T postgres pg_restore --list \
    < "${output}" >/dev/null; then
    echo "pg_restore could not read ${output}; removing it." >&2
    rm -f "${output}"
    exit 1
fi

# A valid archive can still fail during a real restore. Restore it into a
# disposable database, run one corpus query, and always remove the database.
restore_ok=0
drop_restore_db() {
    "${COMPOSE[@]}" exec -T postgres dropdb \
        -U "${db_user}" --if-exists "${restore_db}" >/dev/null 2>&1 || true
}
cleanup_failed_restore() {
    drop_restore_db
    [[ "${restore_ok}" == 1 ]] || rm -f "${output}"
}
trap cleanup_failed_restore EXIT

drop_restore_db
"${COMPOSE[@]}" exec -T postgres createdb -U "${db_user}" "${restore_db}"
# Restore verification shares the running database server. Bound this session's
# maintenance memory and build indexes serially, including on older containers
# with Docker's default 64 MB /dev/shm. The full HNSW index is still restored.
"${COMPOSE[@]}" exec -T \
    -e 'PGOPTIONS=-c max_parallel_maintenance_workers=0 -c maintenance_work_mem=64MB' \
    postgres pg_restore --exit-on-error \
    -U "${db_user}" -d "${restore_db}" --no-owner --no-privileges \
    < "${output}"
"${COMPOSE[@]}" exec -T postgres psql \
    -U "${db_user}" -d "${restore_db}" -Atqc \
    'SELECT count(*) FROM document_chunks' >/dev/null
restore_ok=1
drop_restore_db
trap - EXIT

# Delete backups older than RETAIN_DAYS
chmod 600 "${output}"
find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'vault-*.dump' \
    -mtime "+${RETAIN_DAYS}" -delete
echo "Created ${output} ($(du -h "${output}" | cut -f1))"
