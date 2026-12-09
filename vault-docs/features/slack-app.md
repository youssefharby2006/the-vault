# Slack app

Tier 2. Built. One slash command, answering from the documentation only.

Code: `backend/src/slack_app/`, `backend/src/auth/service_token.py`, the two
`/api/integrations/slack/*` routes in `api.py`.

## What it does

```
/vault how do I set up a workflow?
```

The flow is fixed, with no branching beyond error handling:

1. Slack delivers the command over the Socket Mode WebSocket.
2. The adapter acknowledges at once with an ephemeral "searching" note, because
   Slack gives up after three seconds.
3. It POSTs the question to `/api/integrations/slack/ask` with `stream=false`
   and waits for the whole answer, which is generated exactly as it is for the
   browser.
4. It posts the answer and its numbered sources into the channel through the
   command's response URL, which stays valid for thirty minutes.

Answers post publicly to the channel, and anyone in the workspace can ask.

## Running it

```bash
# from backend/, with the virtualenv active
PYTHONPATH=src python -m slack_app.main
```

On the VM it runs as `ops/vault-slack.service`. There is no Compose service for
it. Required settings: `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `VAULT_API_URL`,
and the service token files. `SLACK_SLASH_COMMAND` defaults to `/vault`.

`backend/src/slack_app/manifest.yaml` is the app manifest to paste into
api.slack.com. The only scope is `commands`: answers go back through the
command's response URL, so no posting permission is needed, and Socket Mode
means Slack never connects inbound, so the host needs no public address.

## Authentication

The adapter is not a browser user. `auth/service_token.py` checks a bearer
token against a SHA-256 digest read from `VAULT_SLACK_TOKEN_HASH_FILE` on every
request, so replacing or removing that file revokes the credential
immediately. No session is created, and the credential cannot reach the
conversation or proposal routes.

`require_slack_service` is mandatory on both Slack routes even when browser
auth is disabled.

## What Slack refuses

`/clickup`, `/notion`, `/docs`, `/comments` and `/attachment` are refused with
an explanation. ADR-004 keeps ClickUp and Notion material on the machine, and a
Slack channel is not on it. The browser is the only place those run.

Nothing is persisted for a Slack question: there is no account to own a
conversation.

## Presentation

The Slack route sets `response_profile: "slack"` itself rather than taking it
from the request, because the profile is a property of where the answer is
going and this route is the only door into Slack. The profile adds delivery
rules to the shared answer prompt: lead with a short conclusion, aim for 3,000
to 6,000 characters, use headings and bullets, cite each material claim with
its marker, and add no Sources section, because the Slack renderer appends the
cited source details itself.

Retrieval, evidence selection and external review are unchanged: only the final
presentation differs.

## Status and failures

`GET /api/integrations/slack/status` returns `status`, `generation`,
`retriever_loaded` and `graph_ready`, behind the same service token. The
adapter checks it before answering.

Failures become an ephemeral reply to the person who asked, plus an optional
operator alert to `VAULT_ALERT_WEBHOOK`: a timeout says to try a narrower
question, a connection failure says The Vault could not be reached. Task
cancellation still propagates during shutdown.

## Further reading

[docs/slack-vm-deployment.md](../../docs/slack-vm-deployment.md), which
describes the VM setup and token creation. Note that its status-check and
refusal lists are older than the code.
