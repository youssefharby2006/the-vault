# Forge gateway handoff: Omar to Youssef

Branch: `forge-endpoints`. Validation date: 2026-09-19.

## What is ready

Authenticated `GET /api/me` and `GET /health` returned HTTP 200 from the
local Docker backend and from the Vault VM using the running API service's
gateway environment. Forge resolves to `100.127.209.119` in both contexts.
The VM API remained healthy after its configuration restart, including the
frontend, with ClickUp sync disabled.

The gateway already exists. This work configures access to it; it does not
rebuild the gateway, crawl ClickUp, or implement/change the connector.

## Runtime contract

| Setting | Value |
|---|---|
| Base URL | `https://forge.taile6b72a.ts.net:8443` |
| Auth | `Authorization: Bearer <personal gateway key>` |
| Source | `CLICKUP_SOURCE=gateway` |
| Credential variable | `VAULT_GATEWAY_KEY` |
| Setup state | `CLICKUP_SYNC_ENABLED=0` on the VM |
| Workspace | `36010450` |

Use the HTTPS hostname, including port 8443. Do not substitute the IP into
the URL or disable certificate verification. The Docker hosts entry changes
address resolution while retaining the hostname for TLS.

Each developer uses their own manager-issued key. Do not copy Omar's key.
Keep keys out of code, reports, screenshots and commits. A key appeared in the
conversation and needs private rotation with the manager; no key is included here.

## The two deployment paths

**Docker development:** `docker-compose.yml` runs the backend. Its existing
`host.docker.internal:host-gateway` entry is retained, and
`forge.taile6b72a.ts.net:100.127.209.119` is added beside it. The backend reads
the ignored root `.env` and optional `backend/.env`; the latter can override
the former. Put `VAULT_GATEWAY_KEY` and `VAULT_GATEWAY_URL` in the appropriate
local file. Gateway source already defaults to `gateway` in this Compose file.
After editing configuration, recreate only the backend. Run the check on the
host first and only then inside the container, as the manager advised: a host
pass followed by a container hang identifies the hosts entry, and rules the
tailnet out, without guessing.

```bash
python3 ops/check_forge_gateway.py --env-file .env
docker compose up -d --no-deps --no-build backend
docker compose exec -T backend python - < ops/check_forge_gateway.py
```

The stdin example is for Bash. In PowerShell:

```powershell
Get-Content -Raw ops/check_forge_gateway.py | docker compose exec -T backend python -
```

**Production VM:** FastAPI runs on the host as `vault-api.service`, using
`/srv/vault/.env.server`. `compose.server.yml` runs its backing services only.
Do not launch a second backend container on this VM. Host Tailscale DNS already
resolves Forge correctly, so `extra_hosts` on PostgreSQL or Ollama would not help.

The environment template now includes the gateway source, exact URL and empty
key placeholder. Existing environment files are intentionally not overwritten
by deployment. The live VM was updated separately to set the missing port and
gateway source; its existing key and disabled sync were retained.

On a future VM, edit these entries in its existing environment file using a
private editor; preserve unrelated settings and keep the file private:

```dotenv
CLICKUP_SOURCE=gateway
VAULT_GATEWAY_URL=https://forge.taile6b72a.ts.net:8443
VAULT_GATEWAY_KEY=<your privately supplied key>
CLICKUP_SYNC_ENABLED=0
```

Do not use shell-style variable expansion in `.env.server`: systemd reads
literal values. After changing it, restart `vault-api` and check application
health. A full example file must never replace an already configured production
environment.

Edit the existing line for a setting rather than appending a second one. A
duplicated name is not an error in systemd or in Compose: the last assignment
silently wins, so the file can read as if a setting were on while the running
service has it off, or the reverse. The live VM already carries five duplicated
names, `CLICKUP_SYNC_ENABLED` among them (`=1` then `=0`), which is why sync
being off there rests on line order rather than on the file saying so once.
Check with:

```bash
grep -oE '^[A-Za-z_][A-Za-z0-9_]*=' /srv/vault/.env.server | sort | uniq -d
```

After this branch is merged and deployed, the diagnostic is available at:

```bash
python3 /srv/vault/current/ops/check_forge_gateway.py --env-file /srv/vault/.env.server
systemctl is-active vault-api
curl --fail --silent http://127.0.0.1:8000/api/health
```

Before deployment, run the diagnostic from a reviewed checkout or send it over
stdin; do not assume a new branch file already exists in the active release.
It sends only two GETs, validates TLS, follows no redirects, prints HTTP status
without bodies/keys, and exits nonzero on failure. It never starts ingestion.

## Where Youssef continues

Read `vault_clickup_ingestion_guide.md`, then
`vault_gateway_setup_for_interns.md` in the original handout. Use its 29 samples
offline; they contain confidential client material and have not been copied into
this repository. The old samples README mentions direct ClickUp authentication;
that is historical sample provenance, not the gateway access contract.

There is already client code in `backend/src/clickup/gateway.py`, with source
selection in `backend/src/clickup/config.py` and `sync.py`, and mocked transport
tests in `backend/tests/test_clickup_gateway.py`. Review/extend these before
creating another connector. This branch leaves them unchanged.

The existing adapter also falls back to `CLICKUP_TOKEN` for compatibility.
Use `VAULT_GATEWAY_KEY` for new setup. A gateway key must never be sent to
`api.clickup.com`. The application config's default source differs from the
Docker default, which is why the VM environment now sets it explicitly.

Available gateway routes documented in the handout:

| GET route | Purpose |
|---|---|
| `/health`, `/api/me`, `/api/stats` | Availability/freshness, identity, counts |
| `/api/spaces` | Spaces |
| `/api/folders?space_id=...` | Client folders |
| `/api/lists?space_id=...&folder_id=...` | Lists |
| `/api/lists/{id}/fields` | Custom field definitions |
| `/api/tasks?limit=500&offset=0` | Paginated tasks, with optional list/space/status filters |
| `/api/tasks/{id}` | Task detail, including `raw` |
| `/api/tasks/{id}/comments` | Comments with nested replies |
| `/api/search?q=...&kind=task` | Search; `kind=comment` is also documented |

Integration requirements to carry forward:

- Use `limit`/`offset` with pages no larger than 500 and respect `total`.
  Confirm response shapes with the existing client/tests; list and detail
  payloads differ. Historical handout counts are not current totals.
- Preserve nested replies. Bot comments are hidden by default; retain bot
  filtering in parsing. Descriptions are briefs, not proof of completed work.
- No ClickUp API pacing is needed for this local mirror. It refreshes nightly
  at 02:00 per the manager; inspect `/health` for current freshness.
- Keep Operations/HR/billing out of ingestion, preserve confidential-space
  restrictions, and filter credentials before persistence or logging. Preserve
  existing application sanitization and access controls.
- The current adapter documents missing attachment-download and ClickUp Docs
  support. Do not infer that the gateway offers ClickUp's native endpoints;
  confirm supported artifact fields with the manager before extending that work.
- Keep sync off until connector scope, parsing, exclusion rules and tests are
  reviewed. Omar's connectivity check is not an ingestion acceptance test.

## Troubleshooting

- `401`/`403`: check the credential and authorization with the manager. An
  unauthenticated request and one carrying an invented key both return 401,
  so a 401 proves the route and TLS are fine and only the credential is not.
- A setting that looks right in `.env.server` but does not behave that way:
  check for a duplicate of that name later in the file.
- Timeout: check DNS, tailnet policy, routing, port 8443 and service availability.
  DNS was the known Docker issue, but a timeout alone does not prove its cause.
- Host succeeds and container fails: check the container's hosts mapping and
  recreate it after editing Compose. Docker does not read the host's Tailscale
  MagicDNS, so without the `extra_hosts` entry the name resolves on the public
  internet and the request hangs rather than failing fast.
- Host also fails: the problem is tailnet access or the gateway itself, not
  Compose. Fix that before editing container configuration.
- An HTTPS URL without `:8443` targets a different service/port.
- Tailscale SSH access for deployment is separate from gateway bearer auth.
  Preserve `tag:ci-vault` -> `tag:intern-vault`, Linux user `vault`, and the VM's
  existing network grants. No new deploy key or VM retagging is needed.

## Local deployment validation

```bash
python ops/validate_forge_setup.py
python -m unittest discover -s ops/tests -v
```

The first command needs Docker Compose and validates configuration without
contacting Forge or reading runtime env-file values. CI runs it alongside the
existing deployment checks. Live gateway access is deliberately not a CI or
deployment prerequisite, so an optional gateway outage cannot block a release.

The Tailscale-only cleanup is a separate PR (#41). This branch is based on
current main and neither reverts that PR's intended behavior nor duplicates its
SSH refactor. Review the combined CI result when merging both branches.
