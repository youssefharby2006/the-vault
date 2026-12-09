"""One writer per document, across threads and across processes.

Two things can run the pipeline at once: several graph runs inside the API
process (each ingest node hands off to asyncio.to_thread), and separate
processes (a CLI run, a second uvicorn worker, the reload child). A threading
lock covers the first, an exclusive lock file covers the second.

The lock is deliberately not a queue. A caller that cannot get the lock inside
`timeout` raises DocumentBusy, and the ingest service treats that as "another
run already owns this document" and moves on. Waiting would only reproduce work
that is already happening.

A held lock is kept warm by a heartbeat thread that touches the file every
HEARTBEAT_SECONDS. That is what lets stale detection be both safe and quick: a
lock that has not been touched recently belongs to a process that is gone, no
matter how long the work legitimately takes. Without the heartbeat the stale
window has to guess at the slowest possible ingest, and guessing low means
stealing a live holder's lock and running two writers over the same files.

No dependency is added for this. filelock and portalocker are the usual answers,
but O_EXCL is atomic on every filesystem the deployment targets and the whole
mechanism is short enough to read in one sitting.
"""

from __future__ import annotations

import logging
import hashlib
import re
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from ingestion_pipeline import document as layout

log = logging.getLogger(__name__)

# How often a live holder touches its lock file.
HEARTBEAT_SECONDS = 30.0

# A lock untouched for this long belongs to a dead process. Because the holder
# heartbeats, this is a multiple of the heartbeat rather than a guess at how
# long a document can take.
STALE_SECONDS = HEARTBEAT_SECONDS * 4

DEFAULT_TIMEOUT = 5.0
POLL_SECONDS = 0.1


class DocumentBusy(RuntimeError):
    """Another thread or process is ingesting this document right now."""


_registry_lock = threading.Lock()
_thread_locks: dict[str, threading.Lock] = {}


def _thread_lock_for(key: str) -> threading.Lock:
    with _registry_lock:
        return _thread_locks.setdefault(key, threading.Lock())


class _Heartbeat:
    """Keeps a held lock file looking alive for as long as the work runs."""

    def __init__(self, path: Path, interval: float = HEARTBEAT_SECONDS):
        self._path = path
        self._interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name=f"lock-heartbeat-{self._path.stem}", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        # wait() returns True when stopped, so this exits promptly on release
        # rather than sleeping out the last interval.
        while not self._stop.wait(self._interval):
            try:
                os.utime(self._path, None)
            except FileNotFoundError:
                return
            except OSError as err:
                log.warning("could not refresh lock %s: %s", self._path.name, err)
                return

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)


def _claim_lock_file(path: Path, deadline: float) -> None:
    """Create the lock file exclusively, or raise DocumentBusy at the deadline."""
    path.parent.mkdir(parents=True, exist_ok=True)

    while True:
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            _drop_if_stale(path)
            if time.monotonic() >= deadline:
                raise DocumentBusy(f"lock held: {path.name}")
            time.sleep(POLL_SECONDS)
            continue
        except OSError as err:
            # An unwritable lock directory is a deployment problem, not
            # contention. Say so rather than looping until the deadline.
            raise RuntimeError(f"cannot create lock {path}: {err}") from err

        with os.fdopen(handle, "w", encoding="utf-8") as lock_file:
            lock_file.write(f"{os.getpid()}\n")
        return


def _drop_if_stale(path: Path) -> None:
    try:
        age = time.time() - path.stat().st_mtime
    except FileNotFoundError:
        return

    if age > STALE_SECONDS:
        log.warning("removing stale lock %s (%.0fs since last heartbeat)", path.name, age)
        path.unlink(missing_ok=True)


@contextmanager
def document_lock(
    key: str, timeout: float = DEFAULT_TIMEOUT, lock_dir: Path | None = None
) -> Iterator[None]:
    """Hold the exclusive right to write the files belonging to `key`."""
    lock_dir = lock_dir or layout.LOCK_DIR
    deadline = time.monotonic() + timeout
    thread_lock = _thread_lock_for(key)

    if not thread_lock.acquire(timeout=timeout):
        raise DocumentBusy(f"in-process ingest already running: {key}")

    # Refresh uses source URLs as keys. A URL cannot be a Windows filename,
    # and slashes or traversal must never create paths outside the lock folder.
    # Preserve existing names for the filesystem-safe ingestion document keys.
    filename = key if re.fullmatch(r"[A-Za-z0-9_-]{1,120}", key) else hashlib.sha256(key.encode()).hexdigest()
    lock_path = lock_dir / f"{filename}.lock"
    heartbeat: _Heartbeat | None = None
    try:
        _claim_lock_file(lock_path, deadline)
        heartbeat = _Heartbeat(lock_path)
        heartbeat.start()
        try:
            yield
        finally:
            heartbeat.stop()
            lock_path.unlink(missing_ok=True)
    finally:
        thread_lock.release()
