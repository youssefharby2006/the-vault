#!/usr/bin/env bash
# Deploy the host-run API as an immutable release directory.
#
#   bash /srv/vault/repo/ops/deploy.sh              deploy origin/main
#   bash /srv/vault/repo/ops/deploy.sh <git-ref>    deploy a specific ref
#   bash /srv/vault/repo/ops/deploy.sh --rollback   go back one release
#
# Why a release directory instead of pulling in place: the new virtualenv is
# built beside the running one and the service only moves once it is complete.
# A failed dependency sync therefore never touches production, and rolling
# back reuses a virtualenv that already exists. Activation still checks backing
# services, migrations, startup, and health; it is not guaranteed to be offline
# or instantaneous.
set -euo pipefail

APP_DIR=/srv/vault
REPO_DIR="${APP_DIR}/repo"
RELEASES="${APP_DIR}/releases"
SHARED="${APP_DIR}/shared"
CURRENT="${APP_DIR}/current"
ENV_FILE="${APP_DIR}/.env.server"
HEALTH_URL="http://127.0.0.1:8000/api/health"
HEALTH_ATTEMPTS=30
HEALTH_INTERVAL=5
KEEP_RELEASES=3
DEFAULT_REF=origin/main

# The five directories ingestion_pipeline/document.py resolves relative to
# its own __file__, which would otherwise be inside the immutable release.
SHARED_INGESTION_DIRS=(scraped_pages chunked_pages embedded_pages ingested locks)
REQUIRED_RELEASE_FILES=(
    compose.server.yml
    ops/vault-api.service
    backend/pyproject.toml
    backend/uv.lock
    backend/src/db/migrations/0001_baseline.sql
    backend/src/db/migrate.py
    backend/src/deployment/sanitizer.py
    frontend/package.json
    frontend/package-lock.json
)

log() { printf '%s  %s\n' "$(date -u +%H:%M:%S)" "$*"; } # 03:05:04  Deploying origin/main...
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; } # >&2 writes errors to standard error.

# ------------------------------------------------------------------ preflight

preflight() {
    [[ -f "${ENV_FILE}" ]] || die "Missing ${ENV_FILE}. Run ops/bootstrap.sh first." # stop if .env.server doesn't exist

    grep -Eq '^[A-Z_]+=.*CHANGE_ME' "${ENV_FILE}" \
        && die "Replace every CHANGE_ME value in ${ENV_FILE} first." # stop if .env variable is set to "CHANGE_ME"

    # The Postgres password is written twice, because systemd's
    # EnvironmentFile does not expand variables. Catch the mismatch here
    # rather than as an opaque connection error forty seconds later.
    local pw
    pw="$(sed -n 's/^POSTGRES_PASSWORD=//p' "${ENV_FILE}" | head -1)"
    [[ -n "${pw}" ]] || die "POSTGRES_PASSWORD is not set in ${ENV_FILE}." # stop if the Postgres password is not found
    grep -q "^DATABASE_URL=.*:${pw}@" "${ENV_FILE}" \
        || die "POSTGRES_PASSWORD and the password inside DATABASE_URL disagree."
    # stop if database password in url does not match database password variable

    # The service must run a pinned CLI at an absolute path, never whatever
    # an interactive shell has updated ~/.local/bin to this week.
    local claude_bin
    claude_bin="$(sed -n 's/^CLAUDE_COMMAND=//p' "${ENV_FILE}" | head -1)"
    [[ "${claude_bin}" == /* ]] \
        || die "CLAUDE_COMMAND must be an absolute path, got '${claude_bin}'."
    [[ -x "${claude_bin}" ]] || die "${claude_bin} is not executable."
    # Absolute paths in linux start with "/"
    # -x means the path exists and is executable

    local image_name image
    for image_name in POSTGRES_IMAGE OLLAMA_IMAGE; do
        image="$(sed -n "s/^${image_name}=//p" "${ENV_FILE}" | head -1)"
        [[ "${image}" =~ @sha256:[0-9a-f]{64}$ ]] \
            || die "${image_name} must be pinned to an immutable sha256 digest."
    done

    # The release builds the browser UI, which the API serves at /.
    command -v npm >/dev/null 2>&1 \
        || die "npm is required to build the frontend (Node 22, deployment plan section 3)."

    command -v auto-embed >/dev/null 2>&1 \
        || die "auto-embed is required for ClickUp and external-page ingestion."
    grep -qx 'AUTH_ENFORCE=1' "${ENV_FILE}" \
        || die "VM releases require AUTH_ENFORCE=1."
    grep -qx 'AUTH_COOKIE_SECURE=1' "${ENV_FILE}" \
        || die "VM releases require AUTH_COOKIE_SECURE=1."
    grep -qx 'HF_HUB_OFFLINE=1' "${ENV_FILE}" \
        || die "The service must run with HF_HUB_OFFLINE=1."
    grep -qx 'SANITIZER_DETECTOR=encoder' "${ENV_FILE}" \
        || die "VM releases require SANITIZER_DETECTOR=encoder."
    grep -qx 'HF_HOME=/srv/vault/shared/huggingface' "${ENV_FILE}" \
        || die "HF_HOME must be /srv/vault/shared/huggingface."
    local client_names
    client_names="$(sed -n 's/^SANITIZER_CLIENT_NAMES_FILE=//p' "${ENV_FILE}" | head -1)"
    # Match main's optional dictionary: a blank setting needs no text file.
    # A configured path must still be usable to avoid an unnoticed typo.
    if [[ -n "${client_names}" ]]; then
        [[ -f "${client_names}" && -r "${client_names}" ]] \
            || die "Configured SANITIZER_CLIENT_NAMES_FILE must be readable; leave it blank to omit the dictionary."
    fi

    systemctl cat vault-api >/dev/null 2>&1 \
        || die "vault-api.service is not installed. Run ops/bootstrap.sh first."
    systemctl is-enabled --quiet vault-api \
        || die "vault-api.service is not enabled. Run ops/bootstrap.sh first."
}

validate_release() {
    local rel="$1" required
    for required in "${REQUIRED_RELEASE_FILES[@]}"; do
        [[ -f "${rel}/${required}" ]] \
            || die "Release ${rel} is missing ${required}."
    done
}

# -------------------------------------------------------------- build release

build_release() {
    # First function argument: the complete Git SHA.
    local sha="$1"

    # Final release directory.
    local rel="${RELEASES}/$1"

    # Checks if a commit is already built
    if [[ -f "${rel}/.complete" ]]; then
        validate_release "${rel}"
        log "Release ${sha:0:12} already built, reusing it."
        return 0
    fi

    log "Building release ${sha:0:12}"
    rm -rf "${rel}"
    mkdir -p "${rel}"
    # A clean export: tracked files only, no .git, nothing writable that
    # should not be.
    git -C "${REPO_DIR}" archive --format=tar "${sha}" | tar -x -C "${rel}"
    validate_release "${rel}"

    local pipeline="${rel}/backend/src/ingestion_pipeline"
    for dir in "${SHARED_INGESTION_DIRS[@]}"; do
        rm -rf "${pipeline:?}/${dir}"
        ln -s "${SHARED}/ingestion/${dir}" "${pipeline}/${dir}"
    done
    rm -rf "${rel}/backend/logs"
    ln -s "${SHARED}/logs" "${rel}/backend/logs"

    # Built at its final path, so nothing is ever relocated afterwards.
    uv sync --project "${rel}/backend" --frozen --no-dev --extra sanitizer

    provision_sanitizer "${rel}"

    build_frontend "${rel}" "${sha}"

    touch "${rel}/.complete"
}

# Cache weights outside releases and prove they load without network access.
provision_sanitizer() {
    local rel="$1" cache
    cache="$(sed -n 's/^HF_HOME=//p' "${ENV_FILE}" | head -1)"
    [[ "${cache}" == "${SHARED}/huggingface" ]] \
        || die "HF_HOME must be ${SHARED}/huggingface in .env.server."
    install -d -m 700 "${cache}"
    HF_HOME="${cache}" PYTHONPATH="${rel}/backend/src" \
        "${rel}/backend/.venv/bin/python" -m deployment.sanitizer --download
    HF_HOME="${cache}" HF_HUB_OFFLINE=1 PYTHONPATH="${rel}/backend/src" \
        "${rel}/backend/.venv/bin/python" -m deployment.sanitizer
}

# The browser UI, compiled into the release and served by the API itself from
# frontend/dist (backend/src/webui). Built before .complete, so a failed build
# is the same non-event as a failed uv sync: the running service is untouched.
build_frontend() {
    local frontend="$1/frontend" sha="$2"
    npm ci --prefix "${frontend}" --no-audit --no-fund
    # The version shown in the topbar, so a page can be matched to a release.
    VITE_APP_VERSION="${sha:0:12}" npm run build --prefix "${frontend}"
    [[ -f "${frontend}/dist/index.html" ]] \
        || die "The frontend build produced no dist/index.html."
    # Only the build needs node_modules, and at a few hundred MB per release
    # it would crowd the three kept releases on a 60 GB disk.
    rm -rf "${frontend}/node_modules"
}

# Apply each tracked SQL migration once. Migration filenames are stored in
# PostgreSQL, so a deploy and a later rollback never accidentally rerun one.
run_migrations() {
    local rel="$1" migration version applied db_user db_name ready i
    local compose=(docker compose --env-file "${ENV_FILE}"
                   -f "${rel}/compose.server.yml")
    db_user="$(sed -n 's/^POSTGRES_USER=//p' "${ENV_FILE}" | head -1)"
    db_name="$(sed -n 's/^POSTGRES_DB=//p' "${ENV_FILE}" | head -1)"

    ready=0
    for ((i = 0; i < 30; i++)); do
        if "${compose[@]}" exec -T postgres pg_isready \
            -U "${db_user}" -d "${db_name}" >/dev/null 2>&1; then
            ready=1
            break
        fi
        sleep 2
    done
    [[ "${ready}" == 1 ]] || { log "PostgreSQL did not become ready."; return 1; }

    "${compose[@]}" exec -T postgres psql \
        -v ON_ERROR_STOP=1 -U "${db_user}" -d "${db_name}" >/dev/null <<'SQL' || return 1
CREATE TABLE IF NOT EXISTS vault_schema_migrations (
    version text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);
SQL

    for migration in "${rel}"/backend/src/db/migrations/*.sql; do
        [[ -f "${migration}" ]] || continue
        version="$(basename "${migration}")"
        [[ "${version}" =~ ^[0-9]{4}_[A-Za-z0-9_-]+\.sql$ ]] \
            || die "Invalid migration filename ${version}."

        applied="$("${compose[@]}" exec -T postgres psql \
            -Atq -U "${db_user}" -d "${db_name}" \
            -c "SELECT 1 FROM vault_schema_migrations WHERE version = '${version}'")" \
            || return 1
        [[ "${applied}" == "1" ]] && continue

        log "Applying database migration ${version}"
        {
            printf 'BEGIN;\n'
            cat "${migration}"
            printf "\nINSERT INTO vault_schema_migrations (version) VALUES (:'migration');\nCOMMIT;\n"
        } | "${compose[@]}" exec -T postgres psql \
            -v ON_ERROR_STOP=1 -v "migration=${version}" \
            -U "${db_user}" -d "${db_name}" || return 1
    done
}

# ------------------------------------------------------------------- activate

# Older releases create clickup_chunks at startup. Restore its name before
# starting one, including the automatic fallback after a failed health check.
# Keep this in the deploy driver: the target release predates the rename.
prepare_document_schema() {
    local rel="$1" db_user db_name
    if [[ ! -f "${rel}/backend/src/db/clickup_chunks.sql" ||
          -f "${rel}/backend/src/db/internal_document_chunks.sql" ]]; then
        return 0
    fi

    db_user="$(sed -n 's/^POSTGRES_USER=//p' "${ENV_FILE}" | head -1)"
    db_name="$(sed -n 's/^POSTGRES_DB=//p' "${ENV_FILE}" | head -1)"
    log "Checking document schema compatibility with the selected legacy release"
    docker compose --env-file "${ENV_FILE}" -f "${rel}/compose.server.yml" \
        exec -T postgres psql -v ON_ERROR_STOP=1 -U "${db_user}" -d "${db_name}" <<'SQL'
BEGIN;
SET LOCAL lock_timeout = '10s';
DO $$
BEGIN
    IF to_regclass('public.internal_document_chunks') IS NOT NULL THEN
        IF to_regclass('public.clickup_chunks') IS NOT NULL THEN
            RAISE EXCEPTION 'Both document tables exist; reconcile them before rollback';
        END IF;
        ALTER TABLE public.internal_document_chunks RENAME TO clickup_chunks;
        ALTER TABLE public.clickup_chunks ALTER COLUMN source_pipeline DROP NOT NULL;
    END IF;
END
$$;
COMMIT;
SQL
}

activate() {
    local rel="$1" model_exit
    [[ -f "${rel}/.complete" ]] || die "Release ${rel} is incomplete." # check if the release contains .complete
    validate_release "${rel}"

    local compose=(docker compose --env-file "${ENV_FILE}"
                   -f "${rel}/compose.server.yml")

    # The corpus schema Postgres applies on its very first start. Copied into
    # shared/ rather than mounted from the release: a bind source inside the
    # release directory changes path with every deploy, and Compose recreates
    # a container whenever its configuration changes, which took the database
    # down for a few seconds on every release.
    install -d -m 755 "${SHARED}/init" || return 1
    install -m 0644 "${rel}/backend/src/db/chunks.sql" "${SHARED}/init/01-chunks.sql" || return 1

    # Validate and start dependencies before changing the live symlink.
    "${compose[@]}" config --quiet || return 1
    "${compose[@]}" up -d || return 1
    model_exit="$(timeout 1800 docker wait vault-ollama-models)" || return 1
    [[ "${model_exit}" == 0 ]] \
        || { log "Ollama model setup exited ${model_exit}."; return 1; }
    # The API owns the automatic ingestion workers. Stop it before touching
    # schemas or switching releases so no old writer races a rename. Operators
    # must also stop separately launched ingestion/cleanup jobs before deploy.
    sudo systemctl stop vault-api || return 1
    prepare_document_schema "${rel}" || return 1
    run_migrations "${rel}" || return 1

    # ln -sfn is not atomic: it unlinks before it creates. A rename is.
    ln -sfn "${rel}" "${CURRENT}.tmp" || return 1
    mv -Tf "${CURRENT}.tmp" "${CURRENT}" || return 1
    # Install the unit from the selected release on upgrades AND rollback.
    # A one-time bootstrap cannot supply startup checks introduced later.
    sudo install -m 0644 "${rel}/ops/vault-api.service" /etc/systemd/system/vault-api.service || return 1
    if systemctl cat vault-slack.service >/dev/null 2>&1 && [[ -f "${rel}/ops/vault-slack.service" ]]; then
        sudo install -m 0644 "${rel}/ops/vault-slack.service" /etc/systemd/system/vault-slack.service || return 1
    fi
    sudo systemctl daemon-reload || return 1
    sudo systemctl restart vault-api || return 1

    # The Slack app shares this release and its virtualenv, so it has to be
    # restarted onto the new code too. try-restart is a no-op when the unit
    # is stopped, and the guard keeps a VM without Slack deploying unchanged.
    if systemctl cat vault-slack.service >/dev/null 2>&1; then
        sudo systemctl try-restart vault-slack || return 1
    fi
}

health_ok() {
    local i
    for ((i = 0; i < HEALTH_ATTEMPTS; i++)); do
        # `.frontend != false` rather than `== true`: a release from before the
        # UI was served has no such field, and rolling back to it must pass.
        # 15 s, because the first health call after a start runs
        # `claude auth status`, which has its own 10 s ceiling; a gate shorter
        # than that could time out on a healthy service and roll it back.
        if curl -fsS --max-time 15 "${HEALTH_URL}" 2>/dev/null \
            | jq -e '.status == "ok" and .frontend != false' >/dev/null 2>&1; then
            return 0
        fi
        sleep "${HEALTH_INTERVAL}"
    done
    return 1
}

# Host dependencies are deployment surface now, so record what is actually
# running. Diff this file when something behaves differently without a deploy.
record_versions() {
    local rel="$1" claude_bin
    claude_bin="$(sed -n 's/^CLAUDE_COMMAND=//p' "${ENV_FILE}" | head -1)"
    {
        echo "deployed_at   $(date -u +%Y-%m-%dT%H:%M:%SZ)"
        echo "release       $(basename "${rel}")"
        echo "claude        $("${claude_bin}" --version 2>&1 | head -1)"
        echo "claude_path   ${claude_bin}"
        echo "uv            $(uv --version 2>&1)"
        echo "node          $(node --version 2>&1 || echo absent)"
        echo "python        $("${rel}/backend/.venv/bin/python" --version 2>&1)"
    } > "${SHARED}/deployed-versions.txt"
    cat "${SHARED}/deployed-versions.txt"
}

prune_releases() {
    local keep=("$@") dir
    for dir in "${RELEASES}"/*; do
        [[ -d "${dir}" ]] || continue
        local skip=0 k
        for k in "${keep[@]}"; do
            [[ "${dir}" == "${k}" ]] && skip=1
        done
        [[ "${skip}" == 1 ]] && continue
        log "Pruning old release $(basename "${dir}")"
        rm -rf "${dir}"
    done
}

# Called indirectly by the EXIT trap below.
# shellcheck disable=SC2329
recover_failed_activation() {
    local status="$1"
    trap - EXIT INT TERM HUP
    [[ "${recovery_needed:-0}" == 1 ]] || return "$status"
    log "Activation failed or was interrupted. Last 80 journal lines:"
    sudo journalctl -u vault-api -n 80 --no-pager >&2 || true
    if [[ -n "${previous}" && -f "${previous}/.complete" && "${previous}" != "${release}" ]]; then
        log "Rolling back to $(basename "${previous}")"
        # Isolate an explicit die/exit inside activation so recovery is reported.
        if (activate "${previous}" && health_ok); then
            record_versions "${previous}" || true
            log "Rolled back and healthy. Failed release: ${release}"
        else
            log "Rollback is also unhealthy. Manual intervention needed."
        fi
    else
        log "No previous complete release to roll back to."
    fi
    return "$status"
}

# ----------------------------------------------------------------------- main

preflight

command -v flock >/dev/null 2>&1 || die "flock is required (install util-linux)."
command -v timeout >/dev/null 2>&1 || die "timeout is required (install coreutils)."
[[ -d "${SHARED}" ]] || die "Missing ${SHARED}. Run ops/bootstrap.sh first."
exec 9>"${SHARED}/deploy.lock"
flock -n 9 || die "Another Vault deployment is already running."

previous=""
[[ -L "${CURRENT}" ]] && previous="$(readlink -f "${CURRENT}")"

if [[ "${1:-}" == "--rollback" ]]; then
    [[ -f "${SHARED}/previous-release" ]] || die "No previous release recorded." # try previous release else stop
    target="$(cat "${SHARED}/previous-release")"
    log "Rolling back to $(basename "${target}")"
    activate "${target}" || die "Could not activate the rollback release."
    health_ok && { record_versions "${target}"; log "Rollback healthy."; exit 0; }
    die "Rollback is not healthy. Check journalctl -u vault-api."
fi

ref="${1:-${DEFAULT_REF}}"
git -C "${REPO_DIR}" fetch --prune --tags origin
sha="$(git -C "${REPO_DIR}" rev-parse "${ref}^{commit}")"
release="${RELEASES}/${sha}"

log "Deploying ${ref} -> ${sha:0:12} (current: $(basename "${previous:-none}"))"
build_release "${sha}"

if [[ -n "${previous}" && -f "${previous}/.complete" && "${previous}" != "${release}" ]]; then
    printf '%s\n' "${previous}" > "${SHARED}/previous-release.tmp"
    mv -f "${SHARED}/previous-release.tmp" "${SHARED}/previous-release"
fi
recovery_needed=1
trap 'recover_failed_activation $?' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

if activate "${release}" && health_ok; then
    recovery_needed=0
    record_versions "${release}"
    # Keep the live release and the one behind it, plus a little history.
    # Release directory names are Git SHAs, never arbitrary filenames.
    # shellcheck disable=SC2012
    mapfile -t recent < <(ls -1dt "${RELEASES}"/*/ 2>/dev/null \
        | head -n "${KEEP_RELEASES}" | sed 's:/*$::')
    prune_releases "${release}" "${previous:-${release}}" "${recent[@]}"
    log "Deployed ${sha:0:12}. Health is ok."
    exit 0
fi

exit 1
