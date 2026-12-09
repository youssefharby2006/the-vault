"""One placeholder per entity, for the whole review.

Scoped to the request rather than the document, because the reviewer compares
documents. If the client were CLIENT_1 in the proposal and CLIENT_2 in the
budget, the cross-document stage would read them as two different companies and
report a conflict that does not exist.

Nothing here is persisted. The mapping lives for one request and dies with it,
which is what keeps the real names off disk and out of logs.
"""

from __future__ import annotations

import re
import threading

from sanitize.ner_detector import PUBLIC_TECHNOLOGY
from sanitize.model import (
    COMMON_WORDS,
    DEFAULT_PREFIX,
    KIND_PREFIXES,
    PLACEHOLDER_TEMPLATE,
    Entity,
)

# Words that carry no identity on their own. A multi-word company name is also
# registered by its distinctive parts so a later bare mention is still caught,
# and these are the parts that must not become entities in their own right.
STOPWORDS = {
    "and", "the", "of", "for", "group", "holdings", "ltd", "limited", "llc",
    "inc", "incorporated", "plc", "gmbh", "sa", "sarl", "bv", "co", "company",
    "corp", "corporation", "partners", "consulting", "services", "solutions",
    "technologies", "international", "global", "trading", "traders", "fz",
    "fzco", "fze", "llp", "pte", "pty",
}

MIN_TOKEN_LENGTH = 4

# A finished placeholder sitting at the end of a stream buffer, and anything
# that could still become one. Both are anchored to the end, because only the
# tail of a buffer is still growing.
_PLACEHOLDER_COMPLETE = re.compile(r"\[\[[A-Z]+_\d+\]\]$")
_PLACEHOLDER_PARTIAL = re.compile(r"\[\[?[A-Z]{0,12}_?\d{0,6}\]?$")


class EntityRegistry:
    """Assigns and remembers the placeholder for every entity in one review."""

    def __init__(self) -> None:
        self._by_key: dict[str, str] = {}
        self._counters: dict[str, int] = {}
        self._originals: dict[str, str] = {}
        self._lock = threading.Lock()

    def placeholder_for(self, entity: Entity) -> str:
        """The placeholder for `entity`, assigning one on first sight.

        Thread safe because documents are analysed concurrently and two threads
        meeting the same client name must not mint two placeholders for it.
        """
        with self._lock:
            existing = self._by_key.get(entity.key)
            if existing is not None:
                return existing

            prefix = KIND_PREFIXES.get(entity.kind, DEFAULT_PREFIX)
            self._counters[prefix] = self._counters.get(prefix, 0) + 1
            placeholder = PLACEHOLDER_TEMPLATE.format(
                prefix=prefix, number=self._counters[prefix]
            )

            self._by_key[entity.key] = placeholder
            self._originals[placeholder] = entity.text
            return placeholder

    def _existing_alias_placeholder(self, entity: Entity) -> str | None:
        """Reuse an existing company placeholder for an obvious longer form.

        Example:
            Acme -> [[CLIENT_1]]
            Acme Corporation -> [[CLIENT_1]]

        We only reuse when every distinctive token of the new name is already
        known and points at the same placeholder. This avoids guessing that
        partially overlapping names are the same entity.
        """
        if entity.kind not in {"client", "partner"}:
            return None

        distinctive_tokens = [
            token
            for token in re.split(r"[^\w]+", entity.text)
            if len(token) >= MIN_TOKEN_LENGTH
            and token.lower() not in STOPWORDS
        ]

        if not distinctive_tokens:
            return None

        with self._lock:
            placeholders = [
                self._by_key.get(token.lower())
                for token in distinctive_tokens
            ]

        # Every meaningful part must already be known.
        if any(placeholder is None for placeholder in placeholders):
            return None

        unique = set(placeholders)

        # And all parts must point to the same previously known entity.
        if len(unique) != 1:
            return None

        return next(iter(unique))
    def register(self, entities: list[Entity]) -> list[Entity]:
        """Take in detected entities and return them plus their sub-tokens.

        A company written in full once and by its short name later leaks on the
        short name alone, so the distinctive parts of a multi-word name become
        entities too, sharing the parent's placeholder. "Northwind Traders LLC"
        registers "Northwind" as well; "Traders" and "LLC" are stopwords and do
        not, because replacing those would corrupt ordinary prose.
        """
        expanded: list[Entity] = []

        for entity in entities:
            # Every spelling has its own placeholder, so restore puts back
            # exactly what was replaced. Sharing the full name's placeholder
            # with its short forms and longer variants wrote the wrong words
            # into answers: "Haddad (Omar)" came back as "Rania Haddad (Omar
            # Haddad)", and "Northwind Group" as "Northwind Traders".
            self.placeholder_for(entity)

            expanded.append(entity)

            # A name from the client-name list is kept whole too: splitting
            # "Pipeline Holdings" would register "Pipeline" and redact the word
            # in every "deal pipeline".
            if (
                entity.kind in {"email", "url", "phone", "identifier", "address"}
                or entity.source == "dictionary"
            ):
                # Mechanical identifiers are atomic. Splitting an email on its
                # parts would replace the domain everywhere it legitimately
                # appears.
                continue

            for token in re.split(r"[^\w]+", entity.text):
                # An acronym in a company's name is its short form: in "DP
                # World ... DP also wants", the second "DP" went out.
                acronym = (
                    entity.kind in {"client", "partner"}
                    and token.isalpha()
                    and token.isupper()
                    and len(token) >= 2
                )
                if len(token) < MIN_TOKEN_LENGTH and not acronym:
                    continue
                if token.lower() in PUBLIC_TECHNOLOGY:
                    # "zoom" from "veltrano.zoom.us" replaced the tool's name
                    # everywhere else in the text.
                    continue
                if token.lower() in STOPWORDS or token.lower() in COMMON_WORDS:
                    # "Health" from "Meridel Health" replaced "health score"
                    # everywhere, and restored it as the company's name.
                    continue

                part = Entity(text=token, kind=entity.kind, source=entity.source)
                if part.key == entity.key:
                    continue

                # Its own placeholder, for the same reason as above.
                self.placeholder_for(part)

                expanded.append(part)

        return expanded

    def restore(self, text: str) -> str:
        """Put the real values back. Used on the way out, never on the way in."""
        with self._lock:
            originals = dict(self._originals)

        for placeholder, original in originals.items():
            text = text.replace(placeholder, original)

        return text

    @staticmethod
    def split_restorable(buffer: str) -> tuple[str, str]:
        """Split a stream buffer into a part safe to restore and a remainder.

        Restoring a stream one token at a time does not work: a model emits
        "[[CLI" and "ENT_1]]" as separate pieces, neither of which matches a
        placeholder, so the real name would never be substituted and the reader
        would be shown the token instead.

        The tail is held only when it could still grow into a placeholder, and
        the whole partial token is held. Splitting on the last "[" was wrong:
        for "[[CLI" it emitted one bracket and kept the other, so the rejoined
        text was "[CLIENT_1]]" and matched nothing.
        """
        if _PLACEHOLDER_COMPLETE.search(buffer):
            # Already whole. Restoring it now is exactly what should happen.
            return buffer, ""

        partial = _PLACEHOLDER_PARTIAL.search(buffer)

        if partial:
            return buffer[: partial.start()], buffer[partial.start() :]

        return buffer, ""

    @property
    def placeholders(self) -> dict[str, str]:
        """Placeholder to original. For rehydration and tests, never for logs."""
        with self._lock:
            return dict(self._originals)

    @property
    def entity_keys(self) -> list[str]:
        with self._lock:
            return list(self._by_key)

    def mapping_for(self, key: str) -> str | None:
        with self._lock:
            return self._by_key.get(key)

    def __len__(self) -> int:
        with self._lock:
            return len(self._originals)
