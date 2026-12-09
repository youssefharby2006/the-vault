"""Logging setup for the backend.

One place decides where log records go. Uvicorn owns the console handler, so
this module only adds an on-premise file sink and sets the level. Everything
written here stays on the machine, per FR-30 and NFR-1.

Import and call `configure_logging()` once at application startup.
"""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

# The graph writes one state snapshot per node, so a single busy day is
# comfortably inside 10 MB x 5 files. Rotation keeps the directory bounded
# without a cron job.
MAX_BYTES = 10 * 1024 * 1024
BACKUP_COUNT = 5

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S%z"

def log_directory() -> Path:
    """Resolve the log directory: LOG_DIR if set, else backend/logs."""
    configured = os.environ.get("LOG_DIR")
    if configured:
        return Path(configured)

    # logging_config.py lives in backend/src, so the parent of the parent is
    # backend/. In the container that resolves to /app/logs.
    return Path(__file__).resolve().parent.parent / "logs"


# The application's own loggers, alongside uvicorn's.
#
# Only "uvicorn.error" was configured, which meant every module logging through
# `getLogger(__name__)` went nowhere: the root logger has no handlers and sits
# at WARNING, so their INFO was dropped before it reached console or file. The
# sweep's whole reporting surface lives at INFO, and so do the lines its safety
# rails are supposed to be loud through: the deletion budget refusing a pass,
# a truncated poll, a re-index cap stopping early. Those guarantees are not
# guarantees if nobody can read them on Monday.
#
# Named packages rather than the root logger, because logging levels are
# hierarchical and this catches `refresh.sweep`, `clickup.sync` and the rest
# without also capturing httpx logging a line for every one of two thousand
# conditional requests.
APPLICATION_LOGGERS = (
    "uvicorn.error",
    "auth",
    "clickup",
    "conversations",
    "db",
    "ingestion_pipeline",
    "notion",
    "refresh",
)


def configure_logging(
    logger_names: tuple[str, ...] = APPLICATION_LOGGERS,
    filename: str = "vault.log",
) -> Path | None:
    """Attach a rotating file handler to the given loggers.

    Returns the log file path, or None when the sink could not be opened.
    A read-only or missing volume must not stop the API from serving, so a
    failure here degrades to console-only logging and says so.
    """
    level = getattr(
        logging,
        os.environ.get("LOG_LEVEL", "INFO").upper(),
        logging.INFO,
    )

    for name in logger_names:
        logging.getLogger(name).setLevel(level)

    directory = log_directory()
    log_path = directory / filename
    targets = [logging.getLogger(name) for name in logger_names]
    if all(
        any(
            isinstance(handler, RotatingFileHandler)
            and Path(handler.baseFilename) == log_path.resolve()
            for handler in logger.handlers
        )
        for logger in targets
    ):
        return log_path

    try:
        directory.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            log_path,
            maxBytes=MAX_BYTES,
            backupCount=BACKUP_COUNT,
            encoding="utf-8",
        )
    except OSError as exc:
        logging.getLogger(logger_names[0]).warning(
            "File logging disabled, could not open %s: %s", directory, exc
        )
        return None

    handler.setLevel(level)
    handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT))

    for logger in targets:
        # Guard against uvicorn's --reload re-importing this module and
        # stacking duplicate handlers on the same logger.
        if not any(
            isinstance(existing, RotatingFileHandler)
            and Path(existing.baseFilename) == log_path.resolve()
            for existing in logger.handlers
        ):
            logger.addHandler(handler)

    return log_path
