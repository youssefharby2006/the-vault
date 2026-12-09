"""The comments table's insert and delete. See load_rows for the mechanism.

Kept as its own module so the names the sync and its tests use stay put; the
work is shared with the ClickUp document table, which needs exactly the same
two operations against a different name.
"""

from __future__ import annotations

from pathlib import Path

from ingestion_pipeline.load_rows import delete_rows, write_rows


def write_comments(path: Path, dsn: str, *, collection: str, source_path: str) -> int:
    """Replace one task's comment chunks with the ones in `path`."""
    return write_rows(
        path, dsn, table="comments", collection=collection, source_path=source_path
    )


def delete_comments(dsn: str, collection: str, source_path: str) -> int:
    """Remove one task's comment chunks. Returns how many rows went."""
    return delete_rows(
        dsn, table="comments", collection=collection, source_path=source_path
    )
