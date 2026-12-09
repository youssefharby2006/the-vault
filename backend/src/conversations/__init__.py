"""What people have asked, and what they were told.

Layered the same way `auth` is, and for the same reason:

    model    what a conversation and a message are, as data
    store    every SQL statement, and no policy
    service  the policy: who may read what, how a turn is numbered
    router   HTTP shapes and status codes, and no policy

The one rule that runs through all of it: **every read and every write is
scoped to the person making it.** There is no query in `store` that takes a
conversation id without also taking a user id, so "whose is this" is not a
check someone can forget to write.
"""
