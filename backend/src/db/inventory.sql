\set ON_ERROR_STOP on

-- Inventory of every document the Vault has indexed, keyed the way
-- document_chunks is keyed, so a sync can answer "do I already have this, and
-- is it still the same text" without reading the chunks themselves.
--
-- This file used to be called clickup.sql, which read as though ClickUp had a
-- store of its own. Inventory is shared across the corpus, internal document,
-- and comment tables, keyed by each connector's collection and source path.
-- ClickUp was the first source to need it; the weekend refresh uses it too.
--
-- This is deliberately not ingestion_manifest. That table is keyed on the chunk
-- report's path, which is an artefact of how a document was produced. This one
-- is keyed on the document's stable identity, which is what a re-sync has in
-- hand before any files exist.
CREATE TABLE IF NOT EXISTS ingested_documents (
    collection    text        NOT NULL,
    source_path   text        NOT NULL,
    document_key  text        NOT NULL,
    source_url    text        NOT NULL,
    title         text        NOT NULL DEFAULT '',
    content_hash  text        NOT NULL,
    chunk_count   integer     NOT NULL DEFAULT 0,
    origin        text        NOT NULL,
    sensitivity   text        NOT NULL DEFAULT 'internal',
    metadata      jsonb       NOT NULL DEFAULT '{}'::jsonb,
    first_seen    timestamptz NOT NULL DEFAULT now(),
    last_indexed  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (collection, source_path)
);

-- Freshness bookkeeping (FR-22 to FR-25), added for the weekend refresh.
--
-- Kept as ALTERs rather than folded into the CREATE above so that a database
-- which already holds an inventory gains the columns instead of being left
-- behind. Every one is idempotent.
ALTER TABLE ingested_documents
    -- The validators a conditional request sends back. Stored as the raw header
    -- text and echoed verbatim, because the only thing that has to understand
    -- an ETag or an HTTP date is the server that issued it. Parsing them here
    -- would add a timezone bug and buy nothing.
    ADD COLUMN IF NOT EXISTS etag                 text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS last_modified        text NOT NULL DEFAULT '',

    -- When the document was last *asked about*, as opposed to last_indexed,
    -- which is when it was last written. A corpus that is being checked and
    -- found unchanged looks identical to one nobody is checking, unless these
    -- are two columns.
    ADD COLUMN IF NOT EXISTS last_checked         timestamptz,

    -- A 5xx or a timeout is an outage, never evidence of deletion (FR-25).
    ADD COLUMN IF NOT EXISTS consecutive_failures integer NOT NULL DEFAULT 0,

    -- A 404 is evidence, but not proof on its own. Soft deletion waits for
    -- three confirmed misses spanning at least 72 hours, so a bad deploy at the
    -- source cannot empty the corpus between Saturday and Sunday.
    ADD COLUMN IF NOT EXISTS consecutive_missing  integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS first_missing_at     timestamptz,

    ADD COLUMN IF NOT EXISTS status               text NOT NULL DEFAULT 'active',

    -- The <lastmod> the source's sitemap advertised the last time this document
    -- was looked at. One sitemap request describes when every page changed, so
    -- a document whose lastmod has not moved needs no request of its own.
    --
    -- A hint, never proof (FR-23). A source that stops updating the date would
    -- freeze the corpus, so a document with no lastmod, or one that has not been
    -- checked in a while, is still fetched conditionally.
    ADD COLUMN IF NOT EXISTS sitemap_lastmod      text NOT NULL DEFAULT '';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ingested_documents_status_check'
    ) THEN
        ALTER TABLE ingested_documents
            ADD CONSTRAINT ingested_documents_status_check
            CHECK (status IN ('active', 'missing', 'soft_deleted'));
    END IF;
END
$$;

-- The sweep's own query: everything in a collection that is still live, oldest
-- check first, so an interrupted run resumes where it left off rather than
-- starting again at the top.
CREATE INDEX IF NOT EXISTS ingested_documents_refresh_idx
    ON ingested_documents (collection, status, last_checked NULLS FIRST);

CREATE INDEX IF NOT EXISTS ingested_documents_origin_idx
    ON ingested_documents (origin, last_indexed DESC);

-- Where each poller got to. One row per sync, so adding Notion later does not
-- need a second table.
--
-- `position` is a watermark, not a timestamp of the last run: it is the highest
-- source-side update time whose documents are all durably indexed. A poll that
-- fails partway leaves it where it was, so the next run re-reads the tail
-- rather than skipping it.
CREATE TABLE IF NOT EXISTS sync_cursors (
    name       text        PRIMARY KEY,
    position   bigint      NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
