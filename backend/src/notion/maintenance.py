"""One Notion maintenance run at a time, across CLI and background workers."""

from ingestion_pipeline.locks import document_lock


def maintenance_lock():
    # Reuse the shared lock directory and heartbeat. Contention defers a run;
    # it must not wait behind a potentially long embedding pass.
    return document_lock("notion-maintenance", timeout=0)
