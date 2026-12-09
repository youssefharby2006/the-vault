from __future__ import annotations

import re
from sanitize.patterns import detect


_PLACEHOLDER = re.compile(
    r"\[\[(CLIENT|PERSON|PARTNER|PROJECT|BRAND|EMAIL|PHONE|URL|ID|REDACTED)_\d+\]\]"
)

_GENERIC_NAMES = {
    "CLIENT": "the client",
    "PERSON": "a person",
    "PARTNER": "a partner",
    "PROJECT": "the project",
    "BRAND": "an internal brand",
    "EMAIL": "an email address",
    "PHONE": "a phone number",
    "URL": "an internal URL",
    "ID": "an internal identifier",
    "REDACTED": "a confidential entity",
}


def external_gate(query: str) -> str | None:
    """Return a public-safe search query, or None if it cannot be made safe."""

    query = query.strip()

    if not query:
        return None

    if _PLACEHOLDER.search(query):
        return None
    
    if detect(query):
        return None
    
    return query