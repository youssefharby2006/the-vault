# Accounts and Access

Who can use The Vault, and how we keep everyone else out.

---

## Why this needed real work

The Vault holds client project history, portal identifiers, and internal
commercial detail. It runs on the company network. Anyone who reaches it can
ask it anything it knows.

The original specification asked for a simple shared login. We built per-person
accounts instead, which is more than was asked for, and the reasoning is worth
stating: a single shared password has no record of who did what, and no way to
remove one leaver without changing the password for everybody. It would have had
to be replaced later anyway.

---

## How someone gets an account

| Step | What happens |
|---|---|
| Sign up | Only company email addresses on an approved list are accepted |
| Password | Checked against strength rules before it is accepted |
| Storage | Never stored. A one-way scrambled version is stored instead |
| Use | The account works immediately |

The password is protected with **Argon2id**, the current recommended standard
for this, deliberately slow and memory-hungry so that guessing at scale is
impractical. Even with full access to the database, the original passwords
cannot be recovered from it.

---

## Sessions, and why we did not use a token

When someone signs in, their session is a **record in our database**, referenced
by a cookie the browser cannot read from JavaScript.

The alternative, and what the original specification suggested, was a
self-contained signed token. We chose differently and documented why:

| | Signed token | Our approach |
|---|---|---|
| Sign out everywhere | Not really possible until it expires | Immediate |
| Revoke a compromised session | Cannot | Immediate |
| Remove a leaver's access | Wait for expiry | Immediate |

With a self-contained token, "log out all devices" is close to meaningless,
because the token keeps working until it expires. With a session record, we
delete the row and access ends that second. For a system holding client data,
that was the right trade.

---

## There is no password reset email, on purpose

No company email relay was ever procured. Rather than route password reset links
through an outside email provider, we do not send them at all.

A reset link is effectively a temporary password. Sending client-adjacent
credentials through a third-party service would undercut the whole on-premise
principle. The sign-in page says "Forgotten? Ask an administrator", because that
is genuinely the only recovery path.

An administrator resets a password directly on the machine, which:

- Requires being on the machine, so there is no remote attack surface
- Ends every existing session for that account immediately
- Writes a permanent audit record of who did it and when

We also removed a flag that claimed to track whether an email address had been
verified. Nothing verified it. A field that implies a protection nobody is
actually providing is worse than not having the field.

---

## Defences against attack

These were hardened after a deliberate adversarial review of the login system.

**Brute force.** Repeated failed attempts lock the account. Attempts are counted
per account and per source.

**Identifying the source correctly.** When traffic passes through a proxy, the
client address is read from a position that a caller cannot forge by adding
headers. Getting this wrong is a classic way rate limiting is bypassed.

**Locked accounts unlock cleanly.** A lockout that had expired was not resetting
its counter properly, so a user could be locked out again immediately. Fixed.

**Password strength upgrades.** As protection settings are strengthened over
time, existing passwords are re-secured on next sign in. The logic now only ever
upgrades, never silently weakens.

**Cross-site request forgery.** State-changing requests carry a token that proves
the request came from our own interface, not from another site the user happens
to have open.

**Audit trail.** Sign-ins, failures, lockouts, password changes and
administrator resets are recorded permanently. Session records are cleaned up
over time; the audit log is deliberately never purged.

---

## Every door is locked

Asking a question and uploading a file both require a valid session. During
this work we found several review and proposal endpoints that had been added
without a login check. They are all gated now.

The interface is reachable only on the company network or by VPN, over an
encrypted connection, and is never exposed to the public internet.

---

## Built for a permissions system we have not built

The specification asks us not to build role-based permissions yet, but to make
adding them later a small change rather than a redesign. Two things carry that:

1. Every session carries a role, which the interface already reads
2. Every document carries a sensitivity label

When per-role access is needed, it becomes a filter on data that already exists,
rather than a schema change and a migration.

---

## Where it stands

Working: per-person accounts, company-domain signup control, strong password
protection, revocable sessions, rate limiting and lockout, request forgery
protection, an audit trail, administrator password reset, and every endpoint
gated.

Two decisions need management sign-off: per-person accounts rather than the
shared login the specification described, and session records rather than signed
tokens. Both are more secure than what was asked for, and both are deviations
that should be acknowledged rather than discovered later.

One open question we cannot answer ourselves: who owns the list of approved
company email domains.
