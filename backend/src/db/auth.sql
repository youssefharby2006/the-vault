\set ON_ERROR_STOP on

-- Who may use the Vault, and how a browser proves it is still them.
--
-- Kept in the same database as the corpus on purpose. There is one machine and
-- one Postgres; a second store for four small tables would be a second thing to
-- back up, restore and keep on-premise for no gain.
--
-- Three rules this schema enforces rather than trusts code to remember:
--   1. an email is stored normalised, so two rows cannot differ only by case
--   2. nothing here holds a secret in the clear, only a SHA-256 of one
--   3. role lives on the user row, so the RBAC filter FR-28 will need is a
--      WHERE clause rather than a redesign (constraint 9)

CREATE TABLE IF NOT EXISTS users (
    id                  uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    -- Normalised to lower case before it ever reaches here. The CHECK is not
    -- decoration: it turns "someone forgot to normalise" into a failed insert
    -- rather than a duplicate account nobody notices for a month.
    email               text        NOT NULL UNIQUE CHECK (email = lower(email)),
    -- Denormalised so the allowed-domain policy can be audited with one query
    -- after the fact, including for accounts created before a domain was
    -- removed from the allowlist.
    email_domain        text        NOT NULL,
    full_name           text        NOT NULL,
    -- Argon2id, encoded in PHC string format. Never a password, never a
    -- reversible transform of one.
    password_hash       text        NOT NULL,
    role                text        NOT NULL DEFAULT 'employee'
                                    CHECK (role IN ('employee', 'admin')),
    status              text        NOT NULL DEFAULT 'active'
                                    CHECK (status IN ('active', 'disabled')),
    password_changed_at timestamptz NOT NULL DEFAULT now(),
    -- Per-account lockout, which is the control that survives an attacker
    -- rotating source addresses. The per-IP limiter below is the other half.
    failed_logins       integer     NOT NULL DEFAULT 0,
    locked_until        timestamptz,
    last_login_at       timestamptz,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS users_domain_idx ON users (email_domain);

-- email_verified_at is gone, for the same reason auth_tokens below is: proving
-- an address needs a link, a link needs mail, and there will be no mail server.
-- Ruled 2026-09-09. Nothing ever set the column, nothing ever gated on it, and
-- the API reported it as `emailVerified` on every user, permanently false.
--
-- Worse than unused: a flag that says "this address is not proven" reads as a
-- protection somebody is relying on, and there was none. An account is usable
-- the moment it is created, which is what the domain allowlist and the
-- password are for.
ALTER TABLE users DROP COLUMN IF EXISTS email_verified_at;

-- One row per signed-in browser. Server-side rather than a self-contained
-- signed token, because logout has to mean something: a stateless token cannot
-- be withdrawn before it expires without a revocation list, which is this table
-- with extra steps. See ADR-002.
CREATE TABLE IF NOT EXISTS user_sessions (
    id                  uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id             uuid        NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    -- SHA-256 of the cookie value. A dump of this table cannot be replayed as a
    -- login. Plain SHA-256 rather than Argon2 is correct here and only here:
    -- the input is 256 bits of CSPRNG output, so there is no guessing to slow
    -- down, and a session lookup happens on every request.
    token_hash          text        NOT NULL UNIQUE,
    -- Second, independent secret for the double-submit CSRF check. Hashed for
    -- the same reason as the session token.
    csrf_hash           text        NOT NULL,
    issued_at           timestamptz NOT NULL DEFAULT now(),
    last_seen_at        timestamptz NOT NULL DEFAULT now(),
    -- Idle expiry, pushed forward as the session is used.
    expires_at          timestamptz NOT NULL,
    -- Hard ceiling that use does not extend, so a stolen cookie cannot be kept
    -- alive forever by an attacker who keeps it warm.
    absolute_expires_at timestamptz NOT NULL,
    revoked_at          timestamptz,
    user_agent          text        NOT NULL DEFAULT '',
    ip                  text        NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS user_sessions_user_idx ON user_sessions (user_id);
CREATE INDEX IF NOT EXISTS user_sessions_expiry_idx ON user_sessions (expires_at);

-- auth_tokens is gone. It held single-use links for address verification and
-- password reset, both of which needed to send mail, and sending mail as the
-- company meant holding a credential for somebody's mailbox. Accounts are now
-- usable the moment they are created, and a forgotten password is reset by an
-- administrator directly in this table's neighbour.
--
-- Dropped rather than left in place: an unused table with a foreign key is a
-- thing a future reader has to work out the status of, and its rows were
-- password equivalents that should not sit around after the flow that made
-- them was removed.
DROP TABLE IF EXISTS auth_tokens;

-- Fixed-window counters for the endpoints an attacker would hammer.
--
-- In the database rather than in process memory for two reasons: a restart must
-- not reset an attacker's budget, and the moment this runs under more than one
-- uvicorn worker an in-process counter is silently wrong by a factor of the
-- worker count.
CREATE TABLE IF NOT EXISTS auth_rate_limits (
    scope        text        NOT NULL,
    -- An email or a client address. Never a password or a token.
    subject      text        NOT NULL,
    window_start timestamptz NOT NULL DEFAULT now(),
    attempts     integer     NOT NULL DEFAULT 0,
    PRIMARY KEY (scope, subject)
);

CREATE INDEX IF NOT EXISTS auth_rate_limits_window_idx
    ON auth_rate_limits (window_start);

-- What happened, for the operator who has to answer "was that account taken
-- over". Deliberately holds no secret: no token, no password, no hash of
-- either (FR-30).
CREATE TABLE IF NOT EXISTS auth_events (
    id         bigserial   PRIMARY KEY,
    at         timestamptz NOT NULL DEFAULT now(),
    event      text        NOT NULL,
    user_id    uuid        REFERENCES users(id) ON DELETE SET NULL,
    -- Kept even when no user matched, which is exactly the case worth reading
    -- later: repeated failures against an address that does not exist.
    email      text        NOT NULL DEFAULT '',
    ip         text        NOT NULL DEFAULT '',
    user_agent text        NOT NULL DEFAULT '',
    detail     text        NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS auth_events_at_idx ON auth_events (at DESC);
CREATE INDEX IF NOT EXISTS auth_events_email_idx ON auth_events (email, at DESC);

-- chunks.sql defines this too, and CREATE OR REPLACE makes the second
-- definition a no-op. Repeated so this file can be applied on its own against a
-- database that predates it, which is what an existing deployment has to do.
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS trigger AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS users_set_updated_at ON users;
CREATE TRIGGER users_set_updated_at
BEFORE UPDATE ON users
FOR EACH ROW EXECUTE FUNCTION set_updated_at();
