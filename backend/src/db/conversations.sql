\set ON_ERROR_STOP on

-- What people have asked, and what they were told.
--
-- These two tables were declared in chunks.sql, which is about the corpus.
-- They are not the corpus: they are keyed on a person, they are read back only
-- by the person who wrote them, and they should disappear when that account
-- does. They moved here so they can carry a foreign key to `users`, which
-- chunks.sql cannot express because it runs before auth.sql exists.
--
-- Moving them was free: nothing in the repository had ever written a row to
-- either table, so there was no data to migrate and no consumer to consult.
-- The block at the bottom handles the one case that is not free, which is a
-- database created before this file existed.
--
-- Apply after auth.sql. Idempotent, so re-running it is safe.

CREATE TABLE IF NOT EXISTS conversations (
    id          uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    -- Cascades. A person who is deleted takes their questions with them, which
    -- is both the obvious behaviour and the one a deletion request asks for.
    user_id     uuid        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title       text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    -- Maintained by the trigger below rather than by the API, so a conversation
    -- cannot be reordered in someone's sidebar without a message to justify it.
    updated_at  timestamptz NOT NULL DEFAULT now(),
    -- Filtered out of the list query, but nothing in the API sets it: deleting
    -- a conversation deletes it. The column is an operator's escape hatch for
    -- hiding a thread without destroying it, reachable only through SQL.
    is_archived boolean     NOT NULL DEFAULT false,
    metadata    jsonb       NOT NULL DEFAULT '{}'::jsonb
);

-- The list query is "this person's conversations, most recent first", so the
-- index covers both halves of it rather than making the planner sort.
CREATE INDEX IF NOT EXISTS conversations_user_recent_idx
    ON conversations (user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id                  bigserial   PRIMARY KEY,
    conversation_id     uuid        NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role                text        NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content             text        NOT NULL,
    -- Position in the thread, assigned by the server. The UNIQUE constraint is
    -- what makes two questions sent at once resolve into two turns instead of
    -- one overwriting the other.
    turn_index          integer     NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    -- Which chunks the answer was built from. This is what makes a stored
    -- answer auditable after the fact: "show me the evidence for what it told
    -- them on Tuesday" is a join, not a guess.
    retrieved_chunk_ids text[],
    model               text,
    prompt_tokens       integer,
    completion_tokens   integer,
    latency_ms          integer,
    -- Holds the rendered citation list, and the failure reason when a turn did
    -- not complete. jsonb rather than columns because the citation shape is
    -- still the API's business, not the schema's.
    metadata            jsonb       NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (conversation_id, turn_index)
);

CREATE INDEX IF NOT EXISTS messages_conversation_turn_idx
    ON messages (conversation_id, turn_index);

-- Reading a conversation is what makes it recent, but nothing in the product
-- reads one except its owner opening it, so the write is the honest signal.
CREATE OR REPLACE FUNCTION touch_conversation_updated_at()
RETURNS trigger AS $$
BEGIN
    UPDATE conversations SET updated_at = now() WHERE id = NEW.conversation_id;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS messages_touch_conversation ON messages;
CREATE TRIGGER messages_touch_conversation
AFTER INSERT ON messages
FOR EACH ROW EXECUTE FUNCTION touch_conversation_updated_at();


-- ---------------------------------------------------------------------------
-- Adopting a table created by an older chunks.sql
-- ---------------------------------------------------------------------------
-- There, `user_id` was `text` with no reference, because `users` did not exist.
-- CREATE TABLE IF NOT EXISTS above leaves such a table untouched, so it is
-- brought forward here.
--
-- The cast is safe because nothing ever wrote to these tables. If a row somehow
-- exists whose user_id is not a uuid, this raises and the whole file stops,
-- which is the correct outcome: a silent failure here would leave the API
-- unable to write and no obvious reason why.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_name = 'conversations'
           AND column_name = 'user_id'
           AND data_type <> 'uuid'
    ) THEN
        ALTER TABLE conversations
            ALTER COLUMN user_id TYPE uuid USING user_id::uuid;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.table_constraints
         WHERE constraint_name = 'conversations_user_id_fkey'
           AND table_name = 'conversations'
    ) THEN
        ALTER TABLE conversations
            ADD CONSTRAINT conversations_user_id_fkey
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;
    END IF;
END
$$;

-- Superseded by conversations_user_recent_idx, which answers the same question
-- and the ordering with it.
DROP INDEX IF EXISTS conversations_user_id_idx;
DROP INDEX IF EXISTS conversations_updated_at_idx;
-- Redundant: the (conversation_id, turn_index) index above serves every lookup
-- this one did.
DROP INDEX IF EXISTS messages_conversation_id_idx;
