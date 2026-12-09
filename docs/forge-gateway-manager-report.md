# Omar's Forge connectivity report

Date: 2026-09-19. Branch: `forge-endpoints`.

## Summary to send to the manager

Omar's connectivity setup is working. Authenticated `/api/me` and `/health`
requests returned HTTP 200 from inside the Docker backend and from the Vault
VM using the running API service's environment. Both resolve Forge to
`100.127.209.119`. The VM backend is active and its application health check
reports `status=ok` and `frontend=true`.

The Docker backend now has the requested Forge hosts entry alongside the
existing host-gateway entry. On the VM, the API runs directly under systemd,
so its persistent environment was corrected: the gateway URL was missing
`:8443`, and `CLICKUP_SOURCE=gateway` was absent. Those two settings are now
applied; the API was restarted and verified healthy. ClickUp ingestion remains
disabled for Youssef's connector work.

The gateway was not rebuilt. Existing network grants, VM tags, Tailscale SSH
deployment authentication, database migrations, rollback behavior and deployment
gates were preserved. No deploy key was generated. Existing credentials were
used privately; none were added to source or reports. A gateway key was shared
in the conversation and should be rotated privately.

Youssef can continue from `docs/forge-gateway-handoff.md`. It identifies the
existing adapter and tests, records the runtime configuration and endpoints,
and carries forward the handout's parsing and confidentiality requirements.

## Repository changes

| File | Change |
|---|---|
| `docker-compose.yml` | Add `forge.taile6b72a.ts.net:100.127.209.119` to backend `extra_hosts`; retain host-gateway |
| `.env.example` | Document the Forge URL and an empty gateway-key placeholder |
| `.env.server.example` | Add explicit gateway source/URL/key settings for the VM; keep sync disabled |
| `compose.server.yml` | Explain that gateway configuration belongs to the systemd API, not a new container |
| `ops/check_forge_gateway.py` | Credential-safe, read-only authenticated connectivity diagnostic |
| `ops/validate_forge_setup.py` | Offline deployment configuration job covering Docker routing, VM settings and ignored secrets |
| `ops/tests/test_forge_gateway.py` | Tests for diagnostic auth, origin restriction, failure handling and env-file loading |
| `.github/workflows/cicd.yml` | Run the offline configuration job without changing production deployment gates |
| This report and `docs/forge-gateway-handoff.md` | Manager summary, runtime evidence and Youssef's next steps |

`.env`, `backend/.env` and `.env.server` were already ignored and are not tracked;
no redundant ignore rule was needed. Confidential handout samples were not added.
No connector implementation or ingestion policy was changed.

## Runtime changes outside Git

- Corrected an existing malformed local `BACKEND_PORT` to the running container's
  port 8000. Preserved credentials and other local environment settings.
- Recreated only the local backend from its existing image, applying the Forge
  hosts mapping. The database and other containers were not recreated.
- Updated only `VAULT_GATEWAY_URL` and `CLICKUP_SOURCE` in the VM's existing
  `/srv/vault/.env.server`, with a private backup under `/srv/vault/shared`.
  Preserved its key and `CLICKUP_SYNC_ENABLED=0`; restarted `vault-api`.

These runtime updates are already applied. Repository templates and diagnostics
will reach future production releases only after this branch is merged/deployed.
Deployment intentionally does not overwrite the VM's persistent environment file.

## Verification and limits

- Offline Forge configuration job passed for both Compose deployment paths.
- All 18 deployment/diagnostic unit tests passed, including activation recovery.
- Existing gateway adapter tests: 26 passed. Five database-backed Linux rollback
  integration cases were skipped on Windows; they require Linux and a disposable
  test database and are covered by the existing CI job.
- Workflow lint and Bash syntax checks passed. Linux `systemd-analyze` validation
  passed in a temporary VM directory without installing or changing service units.
- The actual deployment dispatcher's read-only `check` returned
  `VAULT_RESULT=checked` and SSH exit code 0. This used the current operator's
  VM access, not a new GitHub runner, and did not deploy a release.
- Authenticated `/api/me` and `/health`: HTTP 200 from local host, Docker backend
  and VM service environment. Unauthenticated VM `/api/me`: HTTP 401.
- VM API after restart: active, application health `ok`, frontend healthy,
  ClickUp sync disabled. This is connectivity readiness, not an ingestion run.

## Re-verified 2026-09-20

Run again with the VM's own `VAULT_GATEWAY_KEY` from `/srv/vault/.env.server`,
and from the local Docker backend carrying the new hosts entry:

- VM host, `python3 - --env-file /srv/vault/.env.server` over stdin: `/api/me`
  and `/health` both HTTP 200, exit 0.
- Docker backend: `/etc/hosts` carries `100.127.209.119 forge.taile6b72a.ts.net`,
  and the same diagnostic returns HTTP 200 for both routes.
- Refusal confirmed independently: `/api/me` with no header and with an invented
  key both return HTTP 401.

One defect found on the VM and not yet fixed: `/srv/vault/.env.server` has five
duplicated names, including `CLICKUP_SYNC_ENABLED=1` at line 106 and
`CLICKUP_SYNC_ENABLED=0` at line 138. Last assignment wins in both systemd and
Compose, so sync is off, but it is off by line order rather than by the file
saying so once. Deduplicating it is a VM edit, deliberately not made here.

These checks establish the observed route and configuration behavior. They do
not guarantee future gateway uptime, successful ingestion, or a future release
build. The production deployment driver, service unit, SSH runner and rollback
scripts have no code changes in this branch.
