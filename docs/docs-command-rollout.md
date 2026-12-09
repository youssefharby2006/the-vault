# Deploying combined document search

## Behavior

`/docs <question>` searches the configured Notion and ClickUp document collections
together. `/notion` and `/clickup` remain restricted to their own connector and
collection. All three commands accept the existing optional task/page reference
and question-list syntax. For example:

```text
/docs where is the onboarding checklist
/docs https://www.notion.so/3d3e594a4130808d941fdd026c2ffb72 summarize the checklist
/clickup 868j1zcc7 what does the migration plan require
```

The existing semantic and full-text search, weighted reciprocal rank fusion,
candidate pool, passage diversity, and internal answer route are reused. There
is no new model, reranker, web fallback, or conversational-history feature.
Notion and ClickUp labels accompany citations and survive conversation reloads.

The store is now `internal_document_chunks`. Each row has a required
`source_pipeline` of `notion` or `clickup`; its collection, document identity,
embedding, and other existing fields remain intact. `task_comments`,
`task_attachments`, and the general corpus in `document_chunks` keep their names.

## Before deploying

Take a recoverable database backup and stop API instances plus all separately
running ingestion and cleanup workers. This is a coordinated table rename: old
application processes must not continue querying or writing `clickup_chunks`.

Verify that `CLICKUP_COLLECTION` and `NOTION_COLLECTION` are distinct. The default
names remain `clickup_internal` and `notion_internal`. Custom collections are
supported when inventory rows identify their connector in `origin`.

Inspect the existing collection/model counts before migration:

```sql
SELECT collection, embedding_model, count(*)
FROM clickup_chunks
GROUP BY collection, embedding_model
ORDER BY collection, embedding_model;
```

Both collections must contain embeddings compatible with the query model. The
migration preserves vectors and does not convert models. Resolve incompatible
embeddings separately before enabling combined retrieval.

If an older deployment has a separate `notion_chunks` table, reconcile it first.
This migration upgrades the shared-table schema used by current main; it does
not guess how to merge an older branch's independent store.

## Apply and verify

Deploy the new application code and run the existing startup schema runner from
`backend/`, using that deployment's `DATABASE_URL`:

```bash
python -m src.db.migrate
```

The normal backend entrypoint also runs this command. Fresh Docker volumes mount
the new SQL filename. The upgrade is transactional within the document schema
file and supports repeated startup.

The migration:

1. Renames `clickup_chunks` in place and refuses a state containing both names.
2. Adds provenance, using inventory origin, chunk metadata, and the two known
   default collection mappings. Unknown or contradictory provenance aborts.
3. Preserves content, vectors, IDs, and document timestamps during backfill.
4. Enforces required connector provenance and retains the existing indexes.
5. Preserves the original migration of legacy ClickUp rows out of the general
   corpus, refusing conflicting copies rather than silently deleting them.

Index and trigger names may still start with `clickup_chunks`; this is expected
and avoids rebuilding indexes solely for a naming change.

```sql
SELECT to_regclass('clickup_chunks'), to_regclass('internal_document_chunks');

SELECT source_pipeline, collection, embedding_model, count(*)
FROM internal_document_chunks
GROUP BY source_pipeline, collection, embedding_model
ORDER BY source_pipeline, collection, embedding_model;
```

The old table must be absent. Compare counts to the pre-deployment inventory and
confirm that each collection belongs to the expected connector. On a migration
error, inspect the reported provenance or duplicate-table conflict before
retrying; do not create an empty replacement table to get past the error.

Restart the API and workers. Verify `docs_retriever_loaded` in authenticated
health output, then exercise `/docs`, `/notion`, and `/clickup`. Check a task/page
reference, a mixed-source answer, both citation labels, and a conversation reload.

## Rollback

Use the updated `ops/deploy.sh` from this branch (or main after merge). It stops
the API and its automatic ingestion workers before schema changes and restores
the legacy table name before activating a release that uses `clickup_chunks`.
This applies to `--rollback`, deploying an older commit, and automatic recovery
after a failed deployment health check. The transaction preserves rows, vectors,
indexes, and existing provenance; the extra column becomes nullable for old
writers. Repeated legacy activation is safe. A state containing both table names
is refused without deleting either table, and the old API is not started.

The deploy driver runs from the repository checkout, not from the release it
builds. Before testing this branch on a VM whose checkout is still on old main,
fetch the branch and run its driver explicitly:

```bash
cd /srv/vault/repo
git fetch origin
driver="$(mktemp /srv/vault/shared/deploy-docs.XXXXXX.sh)"
git show origin/feat/unified-docs-search:ops/deploy.sh > "$driver"
bash "$driver" origin/feat/unified-docs-search
```

Keep that driver for `bash "$driver" --rollback` until the repository checkout
has the updated deployment script. Stop any separately launched ingestion or
cleanup jobs before deployment or rollback; the driver only stops API-owned
workers. An older copy of the deployment script cannot perform this schema
rollback automatically.

For deployments managed outside this script, use the manual procedure below.
Stop the new API and all workers first. Coordinate the schema rollback with
restoring the previous application version:

```sql
BEGIN;
ALTER TABLE internal_document_chunks RENAME TO clickup_chunks;
ALTER TABLE clickup_chunks ALTER COLUMN source_pipeline DROP NOT NULL;
COMMIT;
```

Making the extra column nullable lets old writers insert rows without it. Keep
the provenance column and its existing values so a later upgrade can backfill
only newly inserted rows. Restore the backup if data reconciliation is needed.

## Verification coverage

- `test_docs_migration.py`: fresh schema, repeated startup, existing data and
  timestamp preservation, custom collections, unknown/conflicting provenance,
  duplicate tables, and legacy corpus migration/rollback.
- `test_docs_integration.py`: real PostgreSQL semantic and keyword queries,
  combined ranking, equal chunk IDs across collections, task/page scope,
  isolated replacement/deletion, authenticated API streaming and JSON responses,
  saved citation provenance, and exclusion from general planner history.
- Existing ClickUp and Notion integration tests exercise actual local chunking,
  embeddings, synchronization, and cleanup against an isolated database.
- Production frontend browser smoke test: authenticated `/docs` command form,
  combined streamed answer, source labels, and preserved labels after reload.

The new API integration tests use deterministic embedding and answer doubles
around real storage and orchestration. Their ranking assertions establish the
search contract; they do not claim measured semantic accuracy on company data.
Private sample-dependent tests require the uncommitted sample export to run.
