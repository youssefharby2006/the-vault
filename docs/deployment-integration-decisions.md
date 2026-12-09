# Deployment integration decisions

Decisions selected for `deploy-main-integration` on 2026-09-14.

| Requirement | Selected implementation |
|---|---|
| Bring main into deploy | Branch from merged deploy, merge main, preserve its application routes, features and tests. |
| Database schemas | Run idempotent application schema setup before every API start, alongside numbered deployment migrations. |
| Sanitizer | Install the sanitizer extra, provision a shared cache during deployment, and verify offline inference before activation and on startup. |
| Slack authentication | Dedicated, revocable service token limited to Slack question/status routes; no browser account, session, or shared conversation history. |
| Slack response/indexing | Return one complete JSON answer, never stream to Slack; reuse main's tracked background indexing lifecycle once per answer. |
| VM feature configuration | Browser login required; Slack, ClickUp, attachments and weekend refresh require explicit setup. |
| Release source | Default to origin/main; specify origin/deploy-main-integration while testing this PR. |

The requester subsequently made the manual client-name dictionary optional.
A blank `SANITIZER_CLIENT_NAMES_FILE` requires no text file; automatic
sanitization remains enabled, with main's warning about ambiguous client names.

Review follow-up, 2026-09-15: the Slack route refuses `/clickup`, `/comments`
and `/attachment`. ADR-004 rules that nothing from ClickUp leaves the machine,
and an answer posted into a Slack channel has left it. This is the safe
default, not a product ruling; allowing any of those commands in Slack needs
an amendment to ADR-004 first. The other changes from that review (Slack
rendering, the external-source label, the Postgres init mount, the health
gate timing) are listed in [pr-31-vm-impact.md](pr-31-vm-impact.md).

See [VM integration testing](vm-integration-testing.md) for setup and acceptance.
