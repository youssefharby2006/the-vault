"""Who may use the Vault, and how a browser proves it is still them.

Layered so no layer knows more than it needs:

    validation  the rules a value must satisfy, and nothing else
    passwords   hashing, behind an interface
    tokens      making and hashing secrets
    store       every SQL statement, and no policy
    email       delivering a link, behind an interface
    service     the policy: what signup, login, reset and verify actually mean
    router      HTTP shapes, cookies and status codes, and no policy
    deps        the dependency other routers use to require a signed-in user

Nothing above `store` writes SQL and nothing below `service` decides policy, so
swapping Postgres for something else, or Argon2 for something else, is one file
each (NFR-4).
"""
