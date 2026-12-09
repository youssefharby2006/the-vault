"""Write markdown the Vault was handed, where the rest of the pipeline expects it.

scrape.py answers "go and get the page at this URL". This answers "here is the
page, keep it", which is what a source that speaks an API rather than HTTP
needs: the call that told us a document exists already carried its content, and
re-fetching it over plain HTTP would get a login wall.

The output is byte-for-byte the shape scrape.py produces, because everything
downstream depends on that shape and on nothing else:

    chunk.py       runs auto-embed over the file
    parser.py      reads `source_url` out of the front matter to build citations
    embed.py       takes the chunk report from there

Front-matter values are flattened before they are written. parser.py reads the
header by line prefix and document.py splits it on `---`, so a newline or a
`---` inside a task title would silently truncate the document or hand the
parser a value that is not a URL.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from ingestion_pipeline import document as layout
from ingestion_pipeline.document import atomic_write_text

log = logging.getLogger(__name__)

# A front-matter value lives on one line and must not close the block early.
_UNSAFE_IN_VALUE = re.compile(r"[\r\n]+|-{3,}")


def flatten_value(value: str) -> str:
    """One line, with nothing in it that could end the front-matter block."""
    return _UNSAFE_IN_VALUE.sub(" ", str(value)).strip()


def build_front_matter(source_url: str, **extra: object) -> str:
    """The header parser.py reads to resolve a citation back to its source.

    `source_url` is written first and always. parser.py scans only the first ten
    lines for it, so anything that pushed it further down would cost every chunk
    of that document its citation.
    """
    fields = {
        "source_url": source_url,
        **{key: value for key, value in extra.items() if value not in (None, "")},
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }

    lines = ["---"]
    lines += [f"{key}: {flatten_value(value)}" for key, value in fields.items()]
    lines.append("---")

    return "\n".join(lines) + "\n\n"


def store_markdown(
    key: str,
    markdown: str,
    *,
    source_url: str,
    output_dir: Path | None = None,
    **front_matter: object,
) -> Path | None:
    """Write `markdown` as the page for `key`. Returns the path, or None.

    None when there is no usable text. An empty document that reaches the index
    costs a chunk that can be retrieved and cited and says nothing, so it is
    stopped here rather than filtered out later.
    """
    if not markdown or not markdown.strip():
        log.warning("refusing to store an empty document: %s", key)
        return None

    if not source_url or not source_url.strip():
        # Without this the parser falls back to the local file path and every
        # citation on the document points at a path on the Mac mini.
        log.warning("refusing to store a document with no source_url: %s", key)
        return None

    output_dir = output_dir or layout.FETCHED_DIR
    destination = output_dir / f"{key}.md"

    atomic_write_text(
        destination,
        build_front_matter(source_url, **front_matter) + markdown.strip() + "\n",
    )
    log.info("stored %s (%s chars)", destination.name, f"{len(markdown):,}")

    return destination
