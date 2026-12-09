"""A full ingest you can watch, stop, and resume.

A first `--full` pass over the gateway is an hour or more, and until this it
said nothing between log lines and remembered nothing when it died. Three
pieces, kept apart from the sync so the poller inside the API is untouched:

  * `Checkpoint`, a small JSON file recording every task a full run settled
    and the `date_updated` it settled at. A restarted run skips those without
    re-reading them from the gateway, which is where the time goes (two
    requests per task, 0.15 to 1 s each). A task that changed since it was
    settled, or that failed, is not skipped. Written atomically after every
    task, so a crash loses at most the task in flight, and that task's
    database write is itself atomic.
  * `ProgressBar`, redrawn in place on a terminal and printed as a plain line
    every so often when the output is a file, so `nohup` logs stay readable.
  * `FullIngest`, the observer `sync_once` calls: it wires the two together
    and counts across resumed runs.

Why a file rather than the cursor: `--full` reads from 0 and deliberately
never moves the cursor backwards, and the cursor is a watermark over
contiguous success, so it cannot say "these 1,200 tasks, in no particular
order, are done". The checkpoint is only a shortcut. Deleting it costs time,
never correctness: every document is still hash-compared before it is
written.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from clickup.model import Task

CHECKPOINT_VERSION = 1

#: The report fields a checkpoint carries across runs, and their short labels.
COUNTED = (
    ("inserted", "new"),
    ("replaced", "changed"),
    ("unchanged", "same"),
    ("comments_written", "threads"),
    ("chunks_written", "chunks"),
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Checkpoint:
    """What one full ingest has settled so far, on disk."""

    path: Path
    started_at: str = field(default_factory=_now)
    updated_at: str = ""
    total: int = 0
    finished: bool = False
    # task id -> the date_updated it was settled at
    done: dict[str, int] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    errors: int = 0
    runs: int = 0

    @classmethod
    def load(cls, path: Path) -> "Checkpoint | None":
        """The checkpoint at `path`, or None when there is none worth reading.

        A file that does not parse is treated as absent rather than raised:
        it is a shortcut, and a run from scratch is correct, only slower.
        """
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict) or raw.get("version") != CHECKPOINT_VERSION:
            return None
        done = raw.get("done") if isinstance(raw.get("done"), dict) else {}
        counts = raw.get("counts") if isinstance(raw.get("counts"), dict) else {}
        return cls(
            path=path,
            started_at=str(raw.get("started_at") or _now()),
            updated_at=str(raw.get("updated_at") or ""),
            total=int(raw.get("total") or 0),
            finished=raw.get("finished") is True,
            done={str(k): int(v) for k, v in done.items() if isinstance(v, int)},
            counts={str(k): int(v) for k, v in counts.items() if isinstance(v, int)},
            errors=int(raw.get("errors") or 0),
            runs=int(raw.get("runs") or 0),
        )

    def save(self) -> None:
        """Write atomically: a crash mid-write leaves the previous version."""
        self.updated_at = _now()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(
                {
                    "version": CHECKPOINT_VERSION,
                    "started_at": self.started_at,
                    "updated_at": self.updated_at,
                    "total": self.total,
                    "finished": self.finished,
                    "runs": self.runs,
                    "errors": self.errors,
                    "counts": self.counts,
                    "done": self.done,
                },
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        os.replace(temporary, self.path)

    def is_settled(self, task: Task) -> bool:
        """Whether this run already settled the task at its current version."""
        settled_at = self.done.get(task.id)
        return settled_at is not None and settled_at >= task.date_updated

    def mark(self, task: Task) -> None:
        self.done[task.id] = task.date_updated


def _duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m{secs:02d}s"
    return f"{secs}s"


class ProgressBar:
    """One line of progress: redrawn on a terminal, appended to a log."""

    def __init__(
        self,
        stream: TextIO | None = None,
        *,
        interactive: bool | None = None,
        every_seconds: float = 60.0,
    ) -> None:
        self.stream = stream or sys.stderr
        self.interactive = (
            self.stream.isatty() if interactive is None else interactive
        )
        self.every_seconds = every_seconds
        self._last_plain = 0.0
        self._drawn = False

    def line(
        self,
        *,
        done: int,
        total: int,
        counts: dict[str, int],
        errors: int,
        rate_per_min: float | None,
        eta_seconds: float | None,
        width: int | None = None,
    ) -> str:
        """The progress line itself, without control characters."""
        share = done / total if total else 0.0
        numbers = "  ".join(f"{label} {counts.get(key, 0):,}" for key, label in COUNTED)
        tail = f"  err {errors}"
        if rate_per_min is not None:
            tail += f"  {rate_per_min:.1f} tasks/min"
        if eta_seconds is not None:
            tail += f"  ETA {_duration(eta_seconds)}"
        head = f"{done:,}/{total:,} {share:4.0%}"
        text = f"{head}  {numbers}{tail}"
        columns = width or shutil.get_terminal_size((120, 20)).columns
        bar_width = max(10, min(40, columns - len(text) - 4))
        filled = int(round(bar_width * share))
        return f"[{'#' * filled}{'.' * (bar_width - filled)}] {text}"

    def show(self, text: str, *, force: bool = False) -> None:
        if self.interactive:
            columns = shutil.get_terminal_size((120, 20)).columns
            self.stream.write("\r" + text[: columns - 1].ljust(columns - 1))
            self.stream.flush()
            self._drawn = True
            return
        now = time.monotonic()
        if force or now - self._last_plain >= self.every_seconds:
            self.stream.write(text + "\n")
            self.stream.flush()
            self._last_plain = now

    def message(self, text: str) -> None:
        """A line of its own, above the bar."""
        if self.interactive and self._drawn:
            self.stream.write("\n")
            self._drawn = False
        self.stream.write(text + "\n")
        self.stream.flush()

    def close(self) -> None:
        if self.interactive and self._drawn:
            self.stream.write("\n")
            self.stream.flush()
            self._drawn = False


class BarLogHandler(logging.Handler):
    """Log records on a line of their own above the bar, not glued to it.

    A plain stream handler wrote a warning straight after the bar's `\\r`
    line, so it ran on from the bar's text ("... err 0  WARNING clickup: ...").
    """

    def __init__(self, bar: ProgressBar, level: int = logging.WARNING) -> None:
        super().__init__(level)
        self.bar = bar

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.bar.message(self.format(record))
        except Exception:  # noqa: BLE001 - logging must never end the run
            self.handleError(record)


class FullIngest:
    """The observer `sync_once` reports to during a `--full` run.

    Counts are cumulative across resumed runs: the checkpoint holds what
    earlier runs did, and this run's report is added on top, so the bar
    after a resume reads as one ingest rather than restarting at zero.
    """

    def __init__(
        self,
        checkpoint: Checkpoint,
        bar: ProgressBar,
        *,
        clock=time.monotonic,
    ) -> None:
        self.checkpoint = checkpoint
        self.bar = bar
        self._clock = clock
        self._base_counts = dict(checkpoint.counts)
        self._base_errors = checkpoint.errors
        self._started = clock()
        self._processed = 0  # tasks this run actually read, not skipped
        self._total = 0
        # Listed tasks settled so far, this run or an earlier one. Counted
        # against the listing, not the file: a task settled last run that is
        # no longer finished is not part of this ingest.
        self._done = 0
        self.unsettled = 0
        # Whether the source was listed at all. A run that failed before the
        # listing (gateway down, database unreachable) has settled nothing,
        # and must not be mistaken for one that settled everything in it.
        self._listed = False

    # -- the hooks sync_once calls ---------------------------------------

    def phase(self, name: str) -> None:
        self.bar.message(name)

    def listed(self, tasks: list[Task]) -> None:
        # The rate is measured from here, not from construction: the listing
        # alone is minutes on the gateway, and counting it made the first
        # hour's rate read a third of the real one.
        self._started = self._clock()
        self._listed = True
        self._total = len(tasks)
        self.checkpoint.total = self._total
        self.checkpoint.runs += 1
        already = sum(1 for task in tasks if self.checkpoint.is_settled(task))
        self._done = already
        if already:
            self.bar.message(
                f"Resuming: {already:,} of {self._total:,} task(s) already done "
                f"in this ingest, skipping them."
            )
        self.checkpoint.save()
        self._draw(force=True)

    def should_skip(self, task: Task) -> bool:
        return self.checkpoint.is_settled(task)

    def task_done(self, task: Task, settled: bool | None, report: Any) -> None:
        """`settled` is None for a task skipped from the checkpoint."""
        if settled is None:
            self._draw()
            return
        self._processed += 1
        if settled:
            self.checkpoint.mark(task)
            self._done += 1
        else:
            self.unsettled += 1
        self.checkpoint.counts = self._counts(report)
        self.checkpoint.errors = self._base_errors + len(getattr(report, "errors", []))
        self.checkpoint.save()
        self._draw()

    # -- rendering -------------------------------------------------------

    def _counts(self, report: Any) -> dict[str, int]:
        return {
            key: self._base_counts.get(key, 0) + int(getattr(report, key, 0) or 0)
            for key, _ in COUNTED
        }

    def _draw(self, *, force: bool = False) -> None:
        done = self._done
        elapsed = self._clock() - self._started
        rate = self._processed / elapsed * 60 if self._processed and elapsed > 0 else None
        # Remaining counts failures too: they are retried on the next run.
        remaining = max(0, self._total - done - self.unsettled)
        eta = remaining / (rate / 60) if rate else None
        self.bar.show(
            self.bar.line(
                done=done,
                total=self._total,
                counts=self.checkpoint.counts or self._base_counts,
                errors=self.checkpoint.errors,
                rate_per_min=rate,
                eta_seconds=eta,
            ),
            force=force,
        )

    def finish(self, *, stopped: bool) -> None:
        """Mark the ingest complete only when every listed task settled."""
        self._draw(force=True)
        self.bar.close()
        complete = (
            self._listed
            and not stopped
            and self.unsettled == 0
            and self._done >= self._total
        )
        self.checkpoint.finished = complete
        self.checkpoint.save()


def status_text(checkpoint: Checkpoint | None, *, width: int = 100) -> str:
    """What `--status` prints: the bar from the file, and when it moved."""
    if checkpoint is None:
        return "No full ingest has been started (no checkpoint file)."
    bar = ProgressBar(interactive=False)
    done = min(len(checkpoint.done), checkpoint.total) if checkpoint.total else len(checkpoint.done)
    line = bar.line(
        done=done,
        total=checkpoint.total,
        counts=checkpoint.counts,
        errors=checkpoint.errors,
        rate_per_min=None,
        eta_seconds=None,
        width=width,
    )
    state = "finished" if checkpoint.finished else "in progress or interrupted"
    return (
        f"{line}\n"
        f"state: {state}; started {checkpoint.started_at}, last progress "
        f"{checkpoint.updated_at or 'never'}, {checkpoint.runs} run(s)\n"
        f"file: {checkpoint.path}"
    )
