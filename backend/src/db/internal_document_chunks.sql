\set ON_ERROR_STOP on

CREATE EXTENSION IF NOT EXISTS vector;

-- Upgrade the shared ClickUp/Notion store in place. Never create a second
-- populated store or silently choose between two tables after a partial deploy.
DO $$
BEGIN
    IF to_regclass('clickup_chunks') IS NOT NULL THEN
        IF to_regclass('internal_document_chunks') IS NOT NULL THEN
            RAISE EXCEPTION 'Both clickup_chunks and internal_document_chunks exist; reconcile them before migrating';
        END IF;
        ALTER TABLE clickup_chunks RENAME TO internal_document_chunks;
    END IF;
END
$$;

-- Internal documents stay separate from the general documentation corpus.
CREATE TABLE IF NOT EXISTS internal_document_chunks (
    collection      text          NOT NULL,
    chunk_id        text          NOT NULL,
    manifest_path   text          NOT NULL,
    source_path     text          NOT NULL,
    source_name     text          NOT NULL,
    chunk_index     integer       NOT NULL,
    token_count     integer       NOT NULL,
    header_path     text[]        NOT NULL DEFAULT '{}',
    header_text     text          NOT NULL DEFAULT '',
    content         text          NOT NULL,
    metadata        jsonb         NOT NULL DEFAULT '{}',
    embedding_model text          NOT NULL,
    embedding       halfvec(2560) NOT NULL,
    search_vector   tsvector GENERATED ALWAYS AS (
        to_tsvector('english'::regconfig, source_name || ' ' || header_text || ' ' || content)
    ) STORED,
    created_at      timestamptz   NOT NULL DEFAULT now(),
    updated_at      timestamptz   NOT NULL DEFAULT now(),
    PRIMARY KEY (collection, chunk_id)
);

ALTER TABLE internal_document_chunks ADD COLUMN IF NOT EXISTS source_pipeline text;

-- Preserve document timestamps while backfilling provenance. The trigger and
-- index names are retained on upgrade to avoid rebuilding existing indexes.
DROP TRIGGER IF EXISTS clickup_chunks_set_updated_at ON internal_document_chunks;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM internal_document_chunks WHERE source_pipeline IS NULL) THEN
        -- Inventory supports custom collection names. Metadata and the known
        -- defaults cover older chunks without inventory; disagreements abort.
        CREATE TEMP TABLE docs_provenance ON COMMIT DROP AS
        SELECT c.collection, c.chunk_id,
               min(candidate.origin) AS origin,
               count(DISTINCT candidate.origin) AS origins
          FROM internal_document_chunks c
          LEFT JOIN ingested_documents d
            ON d.collection = c.collection AND d.source_path = c.source_path
          CROSS JOIN LATERAL (VALUES
              (c.source_pipeline),
              (d.origin),
              (c.metadata->>'origin'),
              (CASE c.collection
                  WHEN 'clickup_internal' THEN 'clickup'
                  WHEN 'notion_internal' THEN 'notion'
               END)
          ) AS candidate(origin)
         GROUP BY c.collection, c.chunk_id;

        IF EXISTS (
            SELECT 1 FROM docs_provenance
             WHERE origins <> 1 OR origin NOT IN ('clickup', 'notion')
        ) THEN
            RAISE EXCEPTION 'Unknown or conflicting document provenance; repair inventory origin or chunk metadata before migrating';
        END IF;

        UPDATE internal_document_chunks c
           SET source_pipeline = p.origin
          FROM docs_provenance p
         WHERE c.collection = p.collection AND c.chunk_id = p.chunk_id
           AND c.source_pipeline IS NULL;
    END IF;
END
$$;

ALTER TABLE internal_document_chunks ALTER COLUMN source_pipeline SET NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'internal_document_chunks'::regclass
           AND conname = 'internal_document_chunks_pipeline_check'
    ) THEN
        ALTER TABLE internal_document_chunks
            ADD CONSTRAINT internal_document_chunks_pipeline_check
            CHECK (source_pipeline IN ('clickup', 'notion'));
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS clickup_chunks_lexical_idx
    ON internal_document_chunks USING gin (search_vector);
CREATE INDEX IF NOT EXISTS clickup_chunks_source_idx
    ON internal_document_chunks (collection, source_path, chunk_index);
CREATE INDEX IF NOT EXISTS clickup_chunks_embedding_hnsw_idx
    ON internal_document_chunks USING hnsw (embedding halfvec_cosine_ops)
    WITH (m = 16, ef_construction = 64);

CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS trigger AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER clickup_chunks_set_updated_at
BEFORE UPDATE ON internal_document_chunks
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Preserve the original one-time move from the general corpus on old volumes.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM document_chunks old
        JOIN internal_document_chunks current
          ON current.collection = old.collection AND current.chunk_id = old.chunk_id
        WHERE old.collection = 'clickup_internal'
          AND (current.source_pipeline <> 'clickup'
               OR current.source_path <> old.source_path
               OR current.content <> old.content
               OR current.embedding_model <> old.embedding_model
               OR current.embedding::text <> old.embedding::text)
    ) THEN
        RAISE EXCEPTION 'Conflicting legacy ClickUp chunks; reconcile before moving corpus rows';
    END IF;
END
$$;

INSERT INTO internal_document_chunks (
    collection, chunk_id, manifest_path, source_path, source_name, chunk_index,
    token_count, header_path, header_text, content, metadata, embedding_model,
    embedding, created_at, updated_at, source_pipeline
)
SELECT collection, chunk_id, manifest_path, source_path, source_name, chunk_index,
       token_count, header_path, header_text, content, metadata, embedding_model,
       embedding, created_at, updated_at, 'clickup'
  FROM document_chunks
 WHERE collection = 'clickup_internal'
ON CONFLICT (collection, chunk_id) DO NOTHING;

DELETE FROM document_chunks WHERE collection = 'clickup_internal';
