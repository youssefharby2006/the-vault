# The Vault documentation

Engineering documentation for The Vault, written for a Meticulosity engineer
taking the project over from the internship cohort. The codebase is the source
of truth; everything here was checked against the code on 2026-09-22 on branch
`production-hardening`.

Start with the repository [README](../README.md) for the overview, the quick
start and the environment variables. Come here for how the system works, how to
change it safely, and how to run it in production.

## Core documents

| File | Read it for |
|---|---|
| [architecture.md](architecture.md) | The request lifecycle, the layers, and the architectural rules that must not be broken |
| [development.md](development.md) | Where to make a change, how the graph is extended, conventions, which tests to update |
| [operations.md](operations.md) | Runtime dependencies, health, logging, troubleshooting |
| [deployment.md](deployment.md) | CI/CD, the production VM, releases, rollback, backups |
| [configuration.md](configuration.md) | Environment variables grouped by subsystem |
| [known-limitations.md](known-limitations.md) | Technical debt, gaps against the requirements, hazards |

## Feature documents

One file per feature. Tier 1 is what the product cannot answer a question
without; tier 2 is a capability users see or machinery that keeps the product
running; tier 3 is tooling and measurement.

| Feature | Tier | Status |
|---|---|---|
| [Question answering](features/question-answering.md) | 1 | Built |
| [Orchestration and model backends](features/orchestration.md) | 1 | Built |
| [Retrieval](features/retrieval.md) | 1 | Built, no reranker |
| [Corpus ingestion](features/corpus-ingestion.md) | 1 | Partial |
| [Internal sources: ClickUp and Notion](features/internal-sources.md) | 1 | Built, off by default |
| [Sanitization gate](features/sanitization-gate.md) | 1 | Built |
| [Accounts and conversations](features/accounts-and-conversations.md) | 1 | Built |
| [Web front end](features/web-frontend.md) | 1 | Built |
| [Attachment command](features/attachments.md) | 2 | Built, off on the VM |
| [Document reviewer](features/document-reviewer.md) | 2 | Partial against FR-17 to FR-21 |
| [Proposal builder](features/proposal-builder.md) | 2 | Built, never run end to end live |
| [Slack app](features/slack-app.md) | 2 | Built |
| [Weekend freshness sweep](features/freshness-refresh.md) | 2 | Built, off by default |
| [Observability](features/observability.md) | 3 | Partial |
| [Retrieval evaluation](features/retrieval-evaluation.md) | 3 | Built |

## Other material in the repository

These are not part of this set but are still current and worth linking rather
than duplicating.

| Path | What it holds |
|---|---|
| [CLAUDE.md](../CLAUDE.md) | Product constraints, targets, known conflicts, open questions. The product brief, not an engineering guide |
| [The-Vault.md](../The-Vault.md) | The technology-free restatement of the product, the open architecture register and the research protocol |
| [docs/handover/feature-inventory.md](../docs/handover/feature-inventory.md) | The feature-by-feature scan this set was written from, with code line references |
| [docs/adr/](../docs/adr/) | Architecture decision records. Note that ADR-002 and ADR-004 are each used twice, on different branches |
| [docs/retrieval-baseline-2026-09-14.md](../docs/retrieval-baseline-2026-09-14.md) | The retrieval measurement and threshold sweep |
| [docs/gateway-ingestion-runbook.md](../docs/gateway-ingestion-runbook.md) | Running a full ClickUp gateway ingest |
| [docs/clickup-gateway-polling.md](../docs/clickup-gateway-polling.md) | Keeping the ClickUp index current |
| [docs/vm-operations-guide.md](../docs/vm-operations-guide.md) | Every service on the VM in plain language |
| [docs/presentation/](../docs/presentation/) | Manager-level walkthrough of the pipelines |
| [ops/observability/](../ops/observability/) | Prometheus, Grafana and Node Exporter setup |
| [backend/README.md](../backend/README.md) | Working inside `backend/` |
| [backend/src/clickup/README.md](../backend/src/clickup/README.md) | The ClickUp connector in detail |
| [DOCKER.md](../DOCKER.md) | The all-container development workflow |
