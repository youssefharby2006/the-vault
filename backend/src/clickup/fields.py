"""ClickUp custom fields, rendered for the indexed page and the metadata.

The Work Orders lists carry 18 to 23 custom fields, and the ingestion guide
calls them the richest structured metadata in the workspace. They answer the
questions a consultant actually asks: which client is this, who owns the
relationship, what kind of work was it, which portal. None of it was indexed
before, and with the gateway serving no attachments these fields are the main
structured signal left.

They go in the page header rather than into metadata alone, for the reason the
provenance lines do: retrieval scores against the content and the generated
tsvector, and the model answering the question sees the chunk, not the row.

Three rules decide what is rendered, and each one is a cost avoided:

  * `Access & Credentials` is never rendered. It holds client portal logins,
    the ingestion guide puts it permanently out of scope, and the gateway
    already strips it. This is the second lock on that door, because a
    credential can also arrive under a field somebody renames.
  * Formula fields are skipped. They are derived and recompute on their own,
    so indexing them means the content hash changes and the document is
    re-embedded for a number nobody searches on. On a CPU-only embedder that
    is minutes of somebody's afternoon for nothing.
  * An empty field is skipped, or the header fills with "None" and every
    document starts to look alike to the keyword half.

Value shapes were measured against the live corpus on 2026-09-15 and are not
what the field type suggests:

    drop_down   an int, the option's orderindex, not its id
    labels      a list of option id strings
    users       a list of dicts carrying username and email
    date        a 13-character epoch-milliseconds string
    formula     an already-rendered string
    everything else  a plain string
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from clickup import config

log = logging.getLogger(__name__)

#: Never rendered, whatever a list calls it. Compared case-insensitively and
#: without spaces, so "Access and Credentials" and "access&credentials" are the
#: same field to this check.
NEVER_RENDER = frozenset({"accesscredentials", "accessandcredentials"})

#: Derived by ClickUp and recomputed on its own. Indexing one re-embeds the
#: document every time the formula moves.
SKIPPED_TYPES = frozenset({"formula"})


def _normalise(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


def _is_forbidden(name: str) -> bool:
    return _normalise(name) in NEVER_RENDER


def _option_label(field: dict[str, Any], value: Any) -> str:
    """A drop_down's chosen option, by orderindex with an id fallback.

    ClickUp sends the orderindex as an int here rather than the option id,
    which is the opposite of what `labels` does, so both lookups are tried
    before giving up rather than assuming one.
    """
    options = (field.get("type_config") or {}).get("options")
    if not isinstance(options, list):
        return ""
    for option in options:
        if not isinstance(option, dict):
            continue
        if option.get("orderindex") == value or str(option.get("id")) == str(value):
            return str(option.get("name") or option.get("label") or "").strip()
    return ""


def _label_names(field: dict[str, Any], value: Any) -> str:
    """A labels field's chosen labels, resolved by option id."""
    options = (field.get("type_config") or {}).get("options")
    if not isinstance(options, list) or not isinstance(value, list):
        return ""
    by_id = {
        str(option.get("id")): str(option.get("label") or option.get("name") or "").strip()
        for option in options
        if isinstance(option, dict)
    }
    chosen = [by_id.get(str(entry), "") for entry in value]
    return ", ".join(name for name in chosen if name)


def _people(value: Any) -> str:
    """Usernames from a users field. Emails are left out on purpose.

    A name says who owns the work, which is the question being answered. An
    address adds nothing a retrieval query asks for, and it would then travel
    to Claude on every answer built from this document.
    """
    if not isinstance(value, list):
        return ""
    names = []
    for entry in value:
        if isinstance(entry, dict):
            name = str(entry.get("username") or "").strip()
            if name:
                names.append(name)
    return ", ".join(names)


def _date(value: Any) -> str:
    """An epoch-milliseconds string as a plain date."""
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=UTC).date().isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def render_value(field: dict[str, Any]) -> str:
    """One field's value as text, or "" when there is nothing worth rendering."""
    if "value" not in field:
        return ""

    value = field.get("value")
    if value in (None, "", [], {}):
        return ""

    kind = str(field.get("type") or "").lower()

    if kind == "drop_down":
        return _option_label(field, value)
    if kind == "labels":
        return _label_names(field, value)
    if kind == "users":
        return _people(value)
    if kind == "date":
        return _date(value)
    if kind == "checkbox":
        return "yes" if str(value).lower() in {"true", "1", "yes"} else "no"

    text = str(value).strip()
    # A long text field is a description in its own right. Kept whole: the
    # chunker splits the page, and truncating here would lose the end of a
    # deliverables list that the question is about.
    return text


def rendered_fields(raw_fields: Any) -> list[tuple[str, str]]:
    """Every field worth showing, as (name, value), in the order ClickUp sent.

    Never raises on a payload whose shape has drifted: a field that cannot be
    read is dropped and logged, because one odd field must not cost the whole
    document.
    """
    if not isinstance(raw_fields, list):
        return []

    out: list[tuple[str, str]] = []
    for field in raw_fields:
        if not isinstance(field, dict):
            continue

        name = str(field.get("name") or "").strip()
        if not name or _is_forbidden(name):
            continue
        if str(field.get("type") or "").lower() in SKIPPED_TYPES:
            continue
        if config.FIELD_DENYLIST and _normalise(name) in config.FIELD_DENYLIST:
            continue

        try:
            value = render_value(field)
        except Exception:  # noqa: BLE001 - a drifted payload is not worth a crash
            log.warning("custom field %r could not be rendered", name, exc_info=True)
            continue

        if value:
            out.append((name, value))

    return out


def header_lines(raw_fields: Any) -> list[str]:
    """The `Name: value` lines that go under the task's provenance."""
    return [f"{name}: {value}" for name, value in rendered_fields(raw_fields)]


def metadata(raw_fields: Any) -> dict[str, str]:
    """The same fields for the chunk metadata, keyed for a future RBAC filter.

    Prefixed and normalised so a field renamed in ClickUp does not silently
    become a second metadata key with the same meaning.
    """
    return {
        f"clickup_field_{_normalise(name)}": value
        for name, value in rendered_fields(raw_fields)
    }
