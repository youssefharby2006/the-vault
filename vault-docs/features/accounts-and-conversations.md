# Accounts, sessions and saved conversations

Tier 1. Built. Per-person accounts restricted to company email domains, and
server-side chat history scoped to the signed-in person.

Code: `backend/src/auth/`, `backend/src/conversations/`,
`backend/src/webui/`. Decision: ADR-002 (session authentication), ruled
acceptable 2026-09-16.

## There is no email in the product

No SMTP relay was ever procured, so there is no address verification, no
confirmation step and no reset link. An account works the moment it is created;
the domain allowlist and the password are what stand in front of it.
`users.email_verified_at` was dropped on 2026-09-09 along with the field it
fed, because a flag saying an address is unproven reads as a protection
somebody is relying on, and there was none.

A forgotten password is reset by an administrator:

```bash
# from backend/src
python -m auth.reset_password person@example.com
# in Compose
docker compose exec -w /app/src backend python -m auth.reset_password person@example.com
```

It asks for the password twice without echoing it, never takes it as an
argument, applies the same rules as signup, clears any lockout, ends every
session the account has, and writes `password_reset_by_admin` to `auth_events`.

A lockout after repeated wrong passwords is a different thing and clears itself
after `AUTH_LOCKOUT_MINUTES`.

## Endpoints

`/api/auth/*`, in `auth/router.py`:

| Route | Notes |
|---|---|
| `POST /signup` | Gated on `AUTH_ALLOWED_EMAIL_DOMAINS`. An empty allowlist refuses every signup |
| `POST /login` | Rate limited per email and per IP |
| `POST /logout` | Revokes this session |
| `POST /logout-all` | Revokes every session for the account |
| `GET /me` | The signed-in person, including the role claim |
| `POST /change-password` | Rate limited, because it verifies a password and each attempt costs a full Argon2 verify |
| `GET /policy` | The password rules, so the browser can show them |

`/api/conversations`, in `conversations/router.py`: list, create, search, read
one, delete one. Every one of them depends on `auth.deps.current_user`, which
always requires a session, rather than on `enforced_user`, which honours
`AUTH_ENFORCE`. So with the gate off `/api/ask` answers anonymously and nothing
is persisted, while the conversation routes still refuse.

There is deliberately no rename and no message editing: an
assistant turn is the record of what the system said, and a product claiming
grounded, auditable answers cannot also let them be rewritten.
`conversations.is_archived` survives as an operator escape hatch reachable only
through SQL.

## How a session works

| Concern | Detail |
|---|---|
| Passwords | Argon2id, time cost 2, memory 19,456 KiB, parallelism 1. At least 12 characters, mixed case and a digit, checked against a common-password list |
| Session | A row in `user_sessions` plus an HttpOnly cookie. Only SHA-256 hashes are stored |
| Lifetime | Idle 12 hours, absolute 7 days, at most 10 sessions per user |
| CSRF | Double submit: an `X-CSRF-Token` header checked against the session's stored hash on every state-changing request |
| Rate limits | Postgres counters per email and per IP; lockout after 5 failures |
| First admin | The first account created becomes an administrator, under an advisory lock so a race cannot create two |
| Gate | `auth.deps.enforced_user` on ask, upload, review and every proposal route. `AUTH_ENFORCE=0` is a development escape hatch that the deploy preflight refuses |

A session row rather than a self-contained signed token is a deliberate
deviation from the PRD wording, argued in ADR-002: a signed token cannot be
revoked, which would make "sign out everywhere" and an administrator reset
meaningless until expiry.

The role claim reaches the front end through `/api/auth/me` and flows into
`AppShell`. Nothing is gated on it yet, which is what FR-28 asks for.

## Conversations and the planner

`/api/ask` writes both turns, because that is where the latency, the model and
the evidence are known. The question row is written before the graph runs, so
it survives a crash or a disconnect.

Every query is scoped to the signed-in person in the SQL itself, and someone
else's conversation answers 404 rather than 403.

`conversations.service.history_for_prompt` returns the last six turns for the
planner, and only turns recorded from a source in `PLANNER_SOURCES`. A
`/clickup`, `/notion`, `/docs`, `/comments` or `/attachment` turn stays in the
transcript where the person reads it, and never reaches Claude as context. A
turn with no recorded source, which is every turn written before sources were
recorded, is left out too: the safe reading of unknown is local.

History is capped at six messages on both sides. The API truncates and the
client sends the tail.

## Serving the browser UI

`webui/static_site.py` serves `frontend/dist` from the same process and origin
as the API: `/` and every client route return the app shell, `/assets/*` the
content-hashed bundle with a long cache, everything else revalidated. A strict
CSP allows exactly the one inline theme script in `index.html`.
`webui/request_guard.py` refuses cross-site state changes before they reach a
route. The build is optional: without `frontend/dist` the API serves normally
and says so in the log and in `/api/health`.

## Cleanup

Session and rate-limit rows only ever grew: a row per sign-in, marked dead
rather than removed, and a counter per rate-limit window. `auth/cleanup.py`
purges both, inside the weekend window beside the corpus sweep. The session
purge covers all three ways a session dies, including the idle clock.

**With `REFRESH_ENABLED=0` no cleanup runs at all**, so those tables grow
without bound.

`auth_events` is deliberately never purged: it is the audit trail.

## Watch out

- **There is no admin API.** Promoting, disabling and force-signing-out are
  done in SQL; see [operations.md](../operations.md). `require_admin` exists in
  `auth/deps.py` with no caller.
- `messages.retrieved_chunk_ids` is never populated, so "show me the evidence
  behind what it said on Tuesday" is not yet answerable. The graph emits
  sources with a title and a URL, not chunk ids.
- `AUTH_ALLOWED_EMAIL_DOMAINS` has no owner, the same open question as the
  client-name list.
