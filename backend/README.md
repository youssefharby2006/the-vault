# The Vault backend

FastAPI, Python 3.13. Retrieval, the answer graph, the sanitization gate, the
connectors and the background loops. The repository root
[`README.md`](../README.md) is the one that explains how to run the whole
system; this one is for working inside `backend/`.

## Layout

`src/` is flat: every module imports its siblings by bare name
(`from documents...`, `from ingestion_pipeline...`), and `pyproject.toml` puts
`src` on the path for pytest. There is no `backend.src.` prefix anywhere.

| Path | What it is |
|---|---|
| `src/api.py` | Every HTTP route and the composition root: it builds the retrievers, the model servers, the graphs and the background loops |
| `src/orchestration/` | The answer graph. `graph.py` is the state machine; `nodes/` is one file per step |
| `src/retrieve/` | `HybridRetriever`: pgvector cosine plus Postgres full-text, fused with weighted RRF |
| `src/embed/`, `src/LLM/`, `src/claude/`, `src/gemini/` | Embedding and generation, each behind an interface |
| `src/sanitize/`, `src/LLM/sanitizing_server.py` | The gate between client material and any model off this machine |
| `src/clickup/`, `src/notion/`, `src/hubspot_scraper/` | The three sources |
| `src/ingestion_pipeline/` | Chunk, embed, load, and the document inventory every source shares |
| `src/refresh/` | The weekend freshness sweep |
| `src/auth/`, `src/conversations/` | Accounts and sessions; saved transcripts |
| `src/review/`, `src/proposal/`, `src/attachments/` | The document reviewer, the proposal builder, `/attachment` |
| `src/db/` | The SQL schema and `python -m src.db.migrate` |
| `bench/` | Retrieval and sanitizer measurement, run by hand |
| `tests/` | Everything pytest collects. Nothing under `src/` is a test |

## Dependencies

`pyproject.toml` is the source of truth; the container and CI install it with
`uv sync`. `requirements.txt` mirrors it for the documented Windows host setup,
which uses plain pip. **Add a package to both**, or
`tests/test_dependency_manifests.py` fails: four had already gone missing from
the pip side, including `argon2-cffi`, without which a host backend cannot
start.

The `sanitizer` extra (GLiNER and torch) is deliberately optional. Only the
image installs it, because torch is several hundred megabytes and CI never
loads the detector.

## Running the checks

These are the backend half of `.github/workflows/cicd.yml`. Run them from the
repository root with `backend/.venv` and `PYTHONPATH=backend/src`:

```bash
python -m ruff check --select E4,E7,E9,F backend/src backend/tests
python -m compileall -q backend/src backend/tests
python -m pytest backend/tests -q
```

The suite needs PostgreSQL with pgvector. Without it, every test that touches
the database skips itself rather than failing, so a green run proves less than
it looks. CI provides one as a service; locally, start a throwaway:

```bash
docker run -d --name vault-testdb \
  -e POSTGRES_USER=vault -e POSTGRES_PASSWORD=vault_test \
  -e POSTGRES_DB=vault_integration_test \
  -p 127.0.0.1:55432:5432 pgvector/pgvector:pg17
docker exec -i vault-testdb psql -U vault -d vault_integration_test \
  -v ON_ERROR_STOP=1 < backend/src/db/chunks.sql
export DATABASE_URL=postgresql://vault:vault_test@127.0.0.1:55432/vault_integration_test
export TEST_DATABASE_URL=$DATABASE_URL
(cd backend && python -m src.db.migrate)
```

`tests/test_clickup_stop.py` waits on real timers and takes over 90 seconds on
its own. Run targeted files while working; CI is the full gate.

## Things worth knowing before changing anything

- **`src/` holds only what the running product imports.** Scripts that print
  what a layer does live in [`prototypes/manual-checks/`](../prototypes/manual-checks/).
  Three of them used to sit here named `test_*.py` and did their work at
  import.
- **`src/sanitize/` is shared with `main`.** Changes there are owed to `main`
  as well; CLAUDE.md lists what is currently outstanding.
- **One switch picks the ClickUp source.** `clickup/source.py`, never
  `ClickUpClient` directly, or a gateway deployment silently talks to
  api.clickup.com.
- **Migrations run twice in CI**, so every statement in `src/db/*.sql` has to
  be idempotent.
