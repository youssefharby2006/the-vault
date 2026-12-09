"""What may enter the corpus, and what may not.

One field, one refusal, and it defaults to refusing.

The rule it enforces: **the Vault indexes text a source published, never text a
model produced.** A generated proposal is the obvious case, but the reasoning
is older than the proposal builder. If a model's output is indexed, a later
answer cites it, a third answer cites that, and the corpus stops being evidence
and becomes a record of what the machine has previously said. Every claim would
still carry a citation, and none of the citations would mean anything.

Placement is the whole design. The guard sits at the ingestion boundary rather
than inside the proposal builder, because a rule enforced in the feature that
happens to exist today is bypassed by the feature written next year. The
proposal builder also exposes no contribution path at all, which is belt and
braces: two independent reasons a generated proposal cannot reach the index.

Undeclared is refused, not admitted. A path that never thought about provenance
is exactly the path that should not be trusted with it, so the default value is
the refusing one and every legitimate caller states its case.

Nothing can currently reach this with anything but FETCHED. That is on purpose:
the P0 contribution path is later built against a refusal that already exists
and already has a test, rather than having one added to it afterwards.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

#: The page's own text, retrieved from the source that published it.
FETCHED = "fetched"

#: Produced by a model. Never indexable.
GENERATED = "generated"

#: Nobody said. Treated as generated, because the safe reading of silence here
#: is the pessimistic one.
UNDECLARED = "undeclared"

#: The only value that gets in. A set rather than an equality test so adding a
#: second admissible provenance is a one-line change with a visible diff.
ADMITTED = frozenset({FETCHED})


class NotIndexable(Exception):
    """Raised when a document is refused entry to the corpus.

    An exception rather than a boolean because there is no sensible way to
    continue: the caller asked for something to be indexed and it will not be.
    Silently skipping would leave a caller believing the corpus contains
    something it does not.
    """


def admit(provenance: str, *, key: str) -> None:
    """Let this document into the index, or refuse it.

    Returns None on success, so the call reads as the assertion it is and
    cannot be mistaken for a value worth branching on.
    """
    if provenance in ADMITTED:
        return

    # The key, never the content: a refused document may hold anything.
    log.warning(
        "ingestion refused document=%s provenance=%s",
        key,
        provenance if provenance else UNDECLARED,
    )
    raise NotIndexable(
        f"Provenance {provenance or UNDECLARED!r} is not indexable. "
        "The Vault indexes text a source published, not text a model produced."
    )
