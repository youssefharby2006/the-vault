\set ON_ERROR_STOP on

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS document_chunks (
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
    embedding       halfvec(2560)  NOT NULL,
    search_vector   tsvector GENERATED ALWAYS AS (
        to_tsvector(
            'english'::regconfig,
            source_name || ' ' || header_text || ' ' || content
        )
    ) STORED,
    created_at      timestamptz   NOT NULL DEFAULT now(),
    updated_at      timestamptz   NOT NULL DEFAULT now(),
    PRIMARY KEY (collection, chunk_id)
);

CREATE TABLE IF NOT EXISTS ingestion_manifest (
    collection          text        NOT NULL,
    manifest_path       text        NOT NULL,
    content_hash        text        NOT NULL,
    embedding_model     text        NOT NULL,
    embedding_dimension integer     NOT NULL,
    chunk_count         integer     NOT NULL,
    indexed_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (collection, manifest_path)
);

CREATE INDEX IF NOT EXISTS document_chunks_lexical_idx
    ON document_chunks USING gin (search_vector);

CREATE INDEX IF NOT EXISTS document_chunks_manifest_idx
    ON document_chunks (collection, manifest_path);

CREATE INDEX IF NOT EXISTS document_chunks_neighbors_idx
    ON document_chunks (collection, source_path, chunk_index);

-- The column stores halfvec(2560) directly so the HNSW index can cover
-- all 2,560 dimensions (halfvec supports up to 4,000; plain vector caps
-- at 2,000 for HNSW).
CREATE INDEX IF NOT EXISTS document_chunks_embedding_hnsw_idx
    ON document_chunks USING hnsw (embedding halfvec_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- `conversations` and `messages` used to be declared here. They moved to
-- conversations.sql so they could carry a foreign key to `users`, which cannot
-- be written in this file because it runs before auth.sql. Nothing had ever
-- written a row to either, so the move cost no data and no consumer.

CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS trigger AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS document_chunks_set_updated_at ON document_chunks;
CREATE TRIGGER document_chunks_set_updated_at
BEFORE UPDATE ON document_chunks
FOR EACH ROW EXECUTE FUNCTION set_updated_at();
