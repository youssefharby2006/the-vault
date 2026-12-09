"""What a detector has to do.

The seam the sanitization gate turns on. `SanitizationService` takes one of
these and knows nothing else about it, which is what lets the semantic layer be
a generative model, an encoder that classifies spans, or a stub in a test,
without the layers around it moving.

Those layers are the reason this can be swapped at all. Detection is one of
three, and it is the only fallible one:

    patterns.detect     deterministic. Emails, phone numbers, URLs, keys.
    Detector.detect     this. Judgement: which names are a party to this
                        engagement, and which are public technology.
    verify.find_residue the check afterwards, which fails closed.

So a detector is never trusted on its own, and swapping it changes what the
middle layer costs and catches, not whether the gate holds.

The contract is deliberately tiny. `detect` takes text of any length and
returns every confidential entity in it. Windowing, batching, retries and
model loading are the implementation's business, because the right answer
differs completely between a 6000-character prompt to a generative model and a
single forward pass through an encoder.

**Recall is the only metric that matters.** A detector that is ten times faster
and misses one client name is worse than useless: the whole point of the layer
is that nothing confidential leaves. Precision costs a placeholder where none
was needed, which is a legible inconvenience. A miss is a leak.
"""

from __future__ import annotations

from typing import Protocol

from sanitize.model import Entity


class Detector(Protocol):
    """Finds the confidential names in a piece of text."""

    def detect(self, text: str) -> list[Entity]:
        """Every confidential entity in `text`.

        Returns an empty list when there is nothing to find, which is a real
        answer. Raises `SanitizationFailure` when it could not run at all,
        because a detector that silently returns nothing on an outage is a
        detector that fails open.
        """
        ...
