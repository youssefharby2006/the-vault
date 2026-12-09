"""Read back the timing lines a block of work produced.

Shared by the unit tests for the instrumentation and by the pipeline test that
checks it is still wired into the graph. It attaches to `uvicorn.error`, which
is the logger `timing` deliberately writes to, so a change that sent these
lines somewhere invisible would fail here rather than pass quietly.

Not a test module. It has no tests of its own and is imported by name.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any

from timing import EVENT_PREFIX


class CapturedTiming(logging.Handler):
    """Every `VaultTiming` line emitted while attached, already parsed."""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.records: list[dict[str, Any]] = []
        # The graph fans out over documents, and LangGraph runs synchronous
        # nodes on a worker thread, so lines genuinely arrive concurrently.
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if not message.startswith(EVENT_PREFIX):
            return

        payload = message[len(EVENT_PREFIX) :].strip()
        with self._lock:
            self.records.append(json.loads(payload))

    def of(self, event: str, **fields: Any) -> list[dict[str, Any]]:
        """Lines for one event, optionally narrowed to matching fields."""
        return [
            record
            for record in self.records
            if record.get("event") == event
            and all(record.get(key) == value for key, value in fields.items())
        ]

    def stages(self) -> list[str]:
        return [record["stage"] for record in self.of("stage")]


class capture_timing:
    """Collect timing lines for the duration of a `with` block."""

    def __enter__(self) -> CapturedTiming:
        self.handler = CapturedTiming()
        self.logger = logging.getLogger("uvicorn.error")
        self.previous_level = self.logger.level
        # Uvicorn is not running under the tests, so the logger is at its
        # default level and would drop INFO records before the handler saw one.
        self.logger.setLevel(logging.INFO)
        self.logger.addHandler(self.handler)
        return self.handler

    def __exit__(self, *exc_info: object) -> None:
        self.logger.removeHandler(self.handler)
        self.logger.setLevel(self.previous_level)
