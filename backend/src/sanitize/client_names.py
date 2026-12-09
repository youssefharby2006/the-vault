"""The client-name list: names a language model cannot be trusted to see.

A client named like a tool ("Gong", "Breeze") or in ordinary words
("Pipeline") is invisible to a detector that reads language: nothing in the
sentence marks it as a name, and two red teams on 2026-09-14 found these were
the leaks no rule could close. A list somebody owns cannot miss them. Who
owns it is open question 3 in CLAUDE.md; this is where it is read.

One name per line in the file SANITIZER_CLIENT_NAMES_FILE points at. Blank
lines and lines starting with # are ignored. The file holds real client names,
so it is confidential and never committed; client_names.example.txt shows the
format. It is re-read whenever it changes, so the owner edits it without a
restart.

Matching is by whole phrase. A name made only of ordinary or tool words
("Pipeline", "Gong") is found only as written in the list, so a prompt that
says "the deal pipeline" and never "Pipeline" is left alone; any other name is
found in any case. Once found, the gate's substitution ignores case, so every
spelling of that name in that prompt is replaced, "deal pipeline" included:
over-redaction, in the safe direction, and only in prompts that name the
client. A listed name is kept whole as one client and never split into pieces
(see registry.py).
"""

from __future__ import annotations

import logging
import os
import re
import threading
import unicodedata

from sanitize.model import COMMON_WORDS, Entity
from sanitize.ner_detector import PUBLIC_TECHNOLOGY

log = logging.getLogger(__name__)

#: Marks an entity as coming from the list. registry.py keeps these whole.
SOURCE = "dictionary"

_BOUNDARY = r"(?<![^\W_])(?:{})(?![^\W_])"


def _plain(name: str) -> bool:
    """Whether a name is made only of ordinary or tool words."""
    tokens = [t for t in re.split(r"[^\w]+", name.lower()) if t]
    return bool(tokens) and all(
        t in COMMON_WORDS or t in PUBLIC_TECHNOLOGY or t.isdigit() for t in tokens
    )


def _alternation(names: list[str], flags: int = 0) -> re.Pattern[str] | None:
    if not names:
        return None
    return re.compile(_BOUNDARY.format("|".join(re.escape(n) for n in names)), flags)


class ClientNames:
    """Implements `Detector` over a file of client names."""

    def __init__(self, path: str | None):
        self._path = path or None
        self._lock = threading.Lock()
        # None: never read. False: unreadable, already reported.
        self._mtime: float | bool | None = None
        self._names: list[str] = []
        self._exact: re.Pattern[str] | None = None
        self._folded: re.Pattern[str] | None = None
        with self._lock:
            self._reload()

    @property
    def configured(self) -> bool:
        return self._path is not None

    @property
    def count(self) -> int:
        return len(self._names)

    @staticmethod
    def _signature(stat: os.stat_result) -> tuple:
        # Time alone missed a second write inside the same tick: a request that
        # read the file mid-edit cached an empty list, and the finished write,
        # with the same timestamp, was never read (275 of 500 trials stuck).
        return (stat.st_mtime_ns, stat.st_size, stat.st_ino)

    def _reload(self) -> None:
        if self._path is None:
            return
        try:
            before = self._signature(os.stat(self._path))
        except OSError:
            if self._mtime is not False:
                # The count, never the path's contents (FR-30).
                log.error(
                    "SANITIZER_CLIENT_NAMES_FILE is set but cannot be read; "
                    + ("keeping the last list" if self._names else "the client-name list is empty")
                )
                self._mtime = False
            return
        if before == self._mtime:
            return
        try:
            with open(self._path, encoding="utf-8") as handle:
                lines = handle.read().splitlines()
            after = self._signature(os.stat(self._path))
        except OSError:
            log.error("the client-name list could not be read; keeping the last one")
            return
        if after != before:
            # Written while it was read. Not cached, so the next request
            # reads the finished file.
            return

        names = {
            unicodedata.normalize("NFKC", line).strip()
            for line in lines
            if line.strip() and not line.lstrip().startswith("#")
        }
        # Longest first, so "Pipeline Holdings" wins over "Pipeline".
        ordered = sorted((n for n in names if len(n) >= 2), key=len, reverse=True)
        if not ordered and self._names:
            # An empty read of a list that had names is far likelier a
            # half-written file than an owner deleting every client, and an
            # empty list fails open. Kept, and not cached, so the next request
            # re-reads it; emptying the list on purpose means deleting the file.
            log.warning("the client-name list read as empty; keeping the last one")
            return
        self._exact = _alternation([n for n in ordered if _plain(n)])
        self._folded = _alternation([n for n in ordered if not _plain(n)], re.IGNORECASE)
        self._names = ordered
        self._mtime = before
        log.info("client-name list loaded: %d name(s)", len(ordered))

    def detect(self, text: str) -> list[Entity]:
        with self._lock:
            self._reload()
            patterns = [p for p in (self._exact, self._folded) if p is not None]

        found: dict[str, Entity] = {}
        for pattern in patterns:
            for match in pattern.finditer(text):
                entity = Entity(text=match.group(0), kind="client", source=SOURCE)
                found.setdefault(entity.key, entity)
        return list(found.values())
