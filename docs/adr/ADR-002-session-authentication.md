# ADR-002  Server-side sessions in an HttpOnly cookie, not a self-contained token

    Status:  PROPOSED
    Date:    2026-08-30

## Register row

Section 6, row 16 of The-Vault.md, **Authentication**. Currently OPEN. The PRD's
section 10 recommendation is "password login, signed token carrying a role
claim", with no named alternative.

## Requirements it serves

- FR-26, login gates every core endpoint
- FR-27, simple shared employee login for the MVP
- FR-28, RBAC-ready design: a role claim on the session, a `sensitivity` field
  on documents, so enabling RBAC later is a filter change and not a redesign
- NFR-6, credentials hashed with Argon2, secrets outside the repo, every
  endpoint token-gated, login rate-limited
- FR-30, no raw confidential tokens in logs

## Decision

A session is a row in Postgres. The browser holds a 256-bit random secret in an
HttpOnly cookie; the server stores only its SHA-256 and joins to the user row on
every request to resolve the account and its role claim. Logout revokes the row.
A second, readable cookie carries an independent CSRF token, checked as a double
submit against a hash held on the same session row.

This departs from the PRD's wording. The PRD says "signed token", which most
naturally reads as a JWT or an itsdangerous-style signed blob. It is a
deviation, flagged here rather than reconciled silently, and it should be
confirmed or overruled before this ADR is locked.

## Rationale

1. **Logout has to mean something.** The user's brief asks for logout, and a
   self-contained signed token cannot be withdrawn before it expires. The usual
   fix is a revocation list, which is this table with extra steps and a worse
   failure mode: a token that is valid until someone remembers to deny it.
2. **A password reset must end every session.** FR-26's gate is worth little if
   resetting a stolen account's password leaves the attacker's browser signed
   in. With rows, that is one UPDATE. With signed tokens it needs a per-user
   "not before" timestamp, which is server-side session state again, minus the
   audit trail.
3. **The cost is one indexed read on a machine that already has Postgres.**
   The stated argument for stateless tokens is avoiding a lookup per request.
   Every request here already runs pgvector and a keyword index over the same
   database, and generation dominates the p95 budget by three orders of
   magnitude. A primary-key read on a hash is not the constraint.
4. **A disabled account stops working immediately**, rather than at the next
   token expiry. On a single-tenant internal tool, "someone left the company
   this morning" is the realistic revocation event.
5. **The role claim is still a claim.** It travels on the session row, is
   resolved on every request, and reaches the front end through
   `/api/auth/me`. FR-28's seam is unaffected by where the claim is stored.

## Rejected

- **JWT in an HttpOnly cookie.** Loses revocation, which is the requirement
  that drove this. Adds a signing key to manage, rotate and keep out of the
  repo. Its advantage, statelessness across many servers, is worth nothing on
  one Mac mini.
- **JWT plus a denylist.** All the complexity of both designs. Chosen by
  systems that started stateless and discovered they needed revocation.
- **Signed cookie carrying the user id (itsdangerous, Flask-style).** Same
  revocation problem, and the cookie becomes the source of truth for the role,
  so a role change needs the person to sign out and in again.
- **Token in `localStorage` with an `Authorization` header.** Readable by any
  script that reaches the page, which trades a CSRF risk we can close cheaply
  for an XSS risk we cannot. HttpOnly is the stronger default.
- **The null option, HTTP Basic auth behind the reverse proxy.** No signup, no
  reset, no verification, no role claim, no audit trail, no rate limiting, and
  the credential is replayed on every request. Cheap and genuinely considered;
  it fails FR-27 and FR-28 outright.

## Evidence

No benchmark was needed for the latency argument: the alternative saves one
primary-key lookup against a local Postgres, in a request whose p95 budget is
15 seconds and is dominated by generation.

`backend/tests/test_auth_api.py` (54 tests) pins the behaviour that the design
exists for: logout revokes server-side, a replayed cookie fails afterwards, a
reset ends every other session, and a state-changing request without the CSRF
header is refused. Verified 2026-08-30 against PostgreSQL 17.

## Consequences

- Every authenticated request costs one database round trip. If the session
  table ever becomes hot, the fix is a cache in front of the lookup, not a
  change of scheme.
- Sessions and expired link tokens accumulate. `store.purge_expired_sessions`
  and `store.purge_expired_tokens` exist; nothing schedules them yet. That is a
  known gap, listed below.
- The database is now on the critical path for signing in. It already was for
  answering, so this adds no new single point of failure.
- Argon2id runs on the machine that holds the model. Parameters are OWASP's
  lower profile (m=19 MiB, t=2, p=1) rather than the library's defaults
  (64 MiB, 4 lanes) specifically to keep concurrent logins from taking memory
  and threads away from the answer someone is waiting on. If the 16 GB figure
  in NFR-3 turns out to be the real machine, this is one of the levers.

## Interface

`auth.service.AuthService` holds the policy and takes its dependencies through
the constructor. `auth.passwords.PasswordHasher` and `auth.email.EmailSender`
are protocols with one implementation each. `auth.store` holds every SQL
statement and no policy. Replacing Argon2, the mail transport, or Postgres is
one file each; replacing the session scheme is `store` plus `service._open_session`
plus `deps`.

## Reversal

Cheap until accounts exist in a deployment anyone depends on. Moving to signed
tokens later means changing `deps.current_user` and `service._open_session` and
leaving the table in place as a revocation list, which is the design this ADR
rejected. It gets expensive the moment a second service needs to verify a
session without reaching the database, which is not in scope for the MVP and
would be a different product shape.

## Open

- The PRD's "signed token" wording. Needs a ruling.
- Nothing schedules `purge_expired_sessions` or `purge_expired_tokens`.
- `AUTH_ALLOWED_EMAIL_DOMAINS` has no owner. It is the same open question as the
  client-name list for sanitization (PRD section 19, item 3).
- TLS termination is an ops decision this ADR does not make. See README.
