\set ON_ERROR_STOP on

CREATE EXTENSION IF NOT EXISTS vector;

-- Task comments, kept apart from document_chunks on purpose.
--
-- A comment is not the same kind of thing as a document. A HubSpot article or a
-- closed task's report is knowledge that answers a question directly. A comment
-- is metadata about the work: who chased what, why a decision went the way it
-- did, what the client said on the phone. Blending the two would put chatter in
-- front of documentation for every ordinary question, and the two are asked for
-- in different moods: `/work` wants the chatter, everything else wants the
-- documentation.
--
-- Same shape as document_chunks, deliberately, so the whole existing pipeline
-- reaches this table unchanged: chunk.py, parser.py and embed.py neither know
-- nor care where the rows land, and only the final insert differs.
CREATE TABLE IF NOT EXISTS task_comments (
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
        to_tsvector(
            'english'::regconfig,
            source_name || ' ' || header_text || ' ' || content
        )
    ) STORED,
    created_at      timestamptz   NOT NULL DEFAULT now(),
    updated_at      timestamptz   NOT NULL DEFAULT now(),
    PRIMARY KEY (collection, chunk_id)
);

CREATE INDEX IF NOT EXISTS task_comments_lexical_idx
    ON task_comments USING gin (search_vector);

-- What a replace deletes by, and what "show me everything said on this task"
-- reads. Both are the same lookup.
CREATE INDEX IF NOT EXISTS task_comments_source_idx
    ON task_comments (collection, source_path, chunk_index);

-- halfvec for the same reason document_chunks uses it: plain vector caps HNSW
-- at 2,000 dimensions and the embedding model produces 2,560.
CREATE INDEX IF NOT EXISTS task_comments_embedding_hnsw_idx
    ON task_comments USING hnsw (embedding halfvec_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- Defined here as well as in chunks.sql and auth.sql so this file stands alone:
-- it is applied by initdb and by hand, and neither ordering is guaranteed.
-- CREATE OR REPLACE makes the repetition free.
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS trigger AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS task_comments_set_updated_at ON task_comments;
CREATE TRIGGER task_comments_set_updated_at
BEFORE UPDATE ON task_comments
FOR EACH ROW EXECUTE FUNCTION set_updated_at();
