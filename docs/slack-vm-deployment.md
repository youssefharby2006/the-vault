# The Vault Slack app on the VM

> For the combined main application, use [VM integration testing](vm-integration-testing.md).
> It covers required login, service-token Slack authentication, schema setup,
> offline sanitizer provisioning, and the optional integration switches.
> The original setup details below describe the earlier deployment.

Date: 2026-09-09. Branch `slack-app-mvp`, based on `deploy`.

Anyone in the Slack workspace types `/vault <question>`. The answer is posted
into the channel once it is complete, with numbered sources, generated
exactly as it is for the website. Nothing is streamed.

This assumes the VM already runs the API from
[the deployment plan](vm-mvp-deployment-plan.md). The Slack app adds one
systemd unit and no other infrastructure.

## 1. Shape

```text
Slack workspace
      |  outbound WebSocket (Socket Mode), opened by the VM
      v
vault-slack.service        systemd, user vault, 400 MB ceiling
      |  POST http://127.0.0.1:8000/api/integrations/slack/ask
      |  Authorization: Bearer <service token>   {"question": ..., "stream": false}
      v
vault-api.service          the same release, the same virtualenv
```

Socket Mode means Slack never connects inbound. The VM needs no public DNS,
no inbound port, no Tailscale Serve mapping and no request-signature check.
The service token is issued and revoked with `python -m auth.service_token`
(see [VM integration testing](vm-integration-testing.md), section 6); the API
checks its SHA-256 digest on every request and grants it nothing but the two
Slack routes.

The app is five small modules in `backend/src/slack_app/`:

| Module | Job |
|---|---|
| `config.py` | read the environment and the service token file, fail loudly on a bad value |
| `vault_client.py` | one authenticated, non-streaming POST per question, defensive parsing, the error's code and reason |
| `render.py` | Markdown to Slack mrkdwn, numbered sources, the external label, 3000-char sections |
| `alerts.py` | the optional operator webhook, one bounded attempt per failure |
| `main.py` | the slash command: ack, ask, post, and the error messages |

There is no queue, no retry and no state. A burst of commands is bounded by
`VAULT_MAX_CONCURRENT` waiting connections; the API serialises generation.

**Slack answers from the documentation only.** `/clickup`, `/comments` and
`/attachment` read client work, and ADR-004 rules that nothing from ClickUp
leaves the machine; a Slack channel is not on it. The API refuses those
commands on the Slack route before anything is retrieved, and the asker sees
the reason privately. They work in the browser exactly as before.

**Rendering.** The model writes Markdown; Slack renders mrkdwn. Prose is
translated (headings and bold to `*bold*`, italic to `_italic_`, links to
`<url|label>`, list markers to bullets, quotes kept, tables to a padded
monospace block). Fenced code and inline code are escaped and otherwise left
exactly as written, so a `# comment` or a `- flag` inside a script stays what
it is, and a fence is never split between two sections of the message. A
citation marker such as `[1]` passes through unchanged and matches the
numbered sources list. An answer grounded in public web pages carries a
visible "Externally sourced" line above the answer, each such source is
marked `(external: public web page)` in the list, and the notification
preview is prefixed `[External]` (FR-13). The API does not yet supply fetch
timestamps for external pages, in Slack or in the browser.

## 2. Create the Slack app

1. Go to api.slack.com/apps, **Create New App**, **From an app manifest**,
   pick the workspace, paste `backend/src/slack_app/manifest.yaml`.
   The only bot scope is `commands`. Answers travel back through the slash
   command's response URL, which needs no posting scope.
2. **Install to Workspace**. Copy the **Bot User OAuth Token** (`xoxb-...`)
   from OAuth & Permissions.
3. Basic Information, **App-Level Tokens**, generate one with the
   `connections:write` scope. Copy it (`xapp-...`).

## 3. Configure and start

Add to `/srv/vault/.env.server` (the example file carries the same block):

```dotenv
SLACK_BOT_TOKEN=xoxb-...
SLACK_APP_TOKEN=xapp-...
SLACK_SLASH_COMMAND=/vault
VAULT_API_URL=http://127.0.0.1:8000
VAULT_REQUEST_TIMEOUT_SECONDS=180
VAULT_MAX_CONCURRENT=2
```

`VAULT_REQUEST_TIMEOUT_SECONDS` is the API response read timeout (180 seconds
by default). The API returns the complete answer and sources as soon as final
generation finishes. External-page ingestion runs after sending the response;
its embedding time does not hold up Slack. Connection, write and pool timeouts are 10 seconds;
waiting for the Slack app's concurrency gate is outside the read timeout.

Post-response ingestion is best-effort work inside the API process, without a
persistent job queue or automatic retry. A process restart can interrupt it.
Its failures and timings are logged separately as `background_ingestion` and
do not turn a delivered answer into an error. The streaming website path
continues to stream the answer before running ingestion in the graph.

Then, on the VM:

```bash
sudo install -m 0644 /srv/vault/current/ops/vault-slack.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now vault-slack
journalctl -u vault-slack -f
```

A healthy start logs `Starting Slack Socket Mode command=/vault ...` followed
by Bolt's `Bolt app is running!`. From then on `ops/deploy.sh` restarts the
unit with every release; nothing else changes.

## 4. What the user sees

| Situation | Reply |
|---|---|
| `/vault` with no text | ephemeral usage hint |
| `/vault status` | ephemeral availability result, without running a question |
| question accepted | ephemeral "Searching the Vault..." within 3 s |
| answer ready | in-channel message: who asked, the answer, numbered sources |
| answer built on public web pages | the same, with an "Externally sourced" line above it and each external source marked |
| `/vault /clickup ...`, `/comments`, `/attachment` | ephemeral: Slack answers from the documentation only, ask those in the browser |
| API refused the question (`invalid_request`) | ephemeral: the API's own reason, worded for the asker; no operator alert |
| API returned any other error body | ephemeral plain-language failure message |
| API unreachable | ephemeral "not reachable right now" |
| answer took longer than the timeout | ephemeral "took too long" |

Every request failure is also a `vault.slack` log line in the journal with the
user id, failure category, error class, elapsed time and configured read timeout.
Question text, credentials and raw exception messages are excluded from alerts.
Technical diagnostics stay in the journal: both request webhooks and health
monitor webhooks send only plain-language availability/failure notifications.
The command reply copies only an `invalid_request` reason into Slack, which is
the product's own wording written for the asker (a refused command, an empty
question); a failure message is never copied.

To send these incidents to an operators' Slack channel, set the existing
`VAULT_ALERT_WEBHOOK` variable in `/srv/vault/.env.server` to that channel's
incoming webhook URL, then restart `vault-slack`. It is separate from the bot
and app tokens. Choose a private operators' channel; the app cannot verify a
webhook's channel membership. Clear the variable to disable webhook messages.
Alerts cover API timeouts, connection failures, invalid/error
responses, unexpected request errors and failed delivery of replies to Slack.
Each failure makes one best-effort alert attempt, bounded to five seconds,
without retries. An alert delivery failure is logged without suppressing the
user's error reply. If the webhook is empty, failures are logged only.

The existing `vault-health.timer` only checks `/api/health` status transitions.
An individual question can time out while health remains `ok`; request alerts
run independently of that timer. A stopped Slack process cannot send request
alerts, so these do not replace process monitoring.

When Slack times out and disconnects, the API may log `CancelledError` from
its explicit disconnect check. That traceback records the lost client; it
does not identify which stage took too long. Inspect the preceding API timing
logs (including Claude queue wait, execution and embedding times) to locate
the delay. Increasing the read timeout allows a longer wait but does not
resolve the underlying latency.

## 5. Verify

After deploying the status-command change, run `/vault status` in Slack. It
acknowledges immediately, checks `/api/health` with a five-second overall
deadline, and replies only to the asker. It checks generation health plus
loaded retrieval and graph readiness, without invoking RAG or joining the
question concurrency gate. No manifest changes or new Slack scopes are needed.
Receiving its reply also confirms the Slack command and reply paths work.
If the worker is stopped or disconnected, it cannot respond to this command.
Readiness does not guarantee that a later question will succeed, or exercise
an actual database search, embedding, external search or full generation.

From the VM, check the processes and API before submitting a question:

```bash
systemctl is-active vault-slack vault-api
curl -fsS --max-time 10 http://127.0.0.1:8000/api/health
sudo journalctl -u vault-slack -n 30 --no-pager
```

An active process alone does not prove an active Slack connection. The journal
helps diagnose connection failures; the status command checks the live round trip.

```bash
# The non-streaming API path the app depends on, from the VM:
curl -s http://127.0.0.1:8000/api/ask \
  -H 'content-type: application/json' \
  -d '{"question": "what is a workflow?", "stream": false}' | head -c 400

# The unit:
systemctl status vault-slack --no-pager
```

Then, in Slack: `/vault what is a workflow?`

## 6. Local run (Windows, development)

```powershell
Set-Location backend
.\.venv\Scripts\Activate.ps1
$env:PYTHONPATH = "src"
python -m slack_app.main
```

The same variables are read from `backend/.env`. Tests need neither Slack nor
the API:

```powershell
python -m pytest tests/test_slack_app.py -q
```
