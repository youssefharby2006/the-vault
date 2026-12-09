"""Chunk one extracted page with auto-embed.

auto-embed writes its chunk report into the current working directory rather than
to a path you name. Pointing several concurrent runs at one shared cwd means they
compete over the same output names, so each run gets a private temporary
directory and the report is moved to its final name once auto-embed exits.

There are two ways to come back without a report, and callers have to be able
to tell them apart. When auto-embed ran and refused the page, or finished and
wrote nothing, the answer is None: the same bytes get the same answer next
time, so it is a verdict on the page. When auto-embed could not run to the end
at all, because it is missing, hung or was killed, ChunkerUnavailable is
raised: nothing about the page was decided and the next attempt may succeed.
Reporting the second as the first is how a poll started from a shell without
auto-embed on its PATH marked a whole window of tasks settled and never came
back for them.
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from ingestion_pipeline import document as layout

log = logging.getLogger(__name__)

# auto-embed is a Node CLI doing local work; anything past this is a hang, and a
# hang here would hold the document lock for its full stale window.
TIMEOUT_SECONDS = 300


class ChunkerUnavailable(RuntimeError):
    """auto-embed could not run to completion. The same bytes may chunk later."""


def _unavailable(message: str) -> ChunkerUnavailable:
    log.error("%s", message)
    return ChunkerUnavailable(message)


def chunk_file(
    markdown_path: Path, output_dir: Path | None = None
) -> Path | None:
    """Run auto-embed on one markdown file and return the chunk report.

    None when auto-embed ran and produced nothing usable. Raises
    ChunkerUnavailable when it could not be started, timed out, or was killed
    by a signal.
    """
    output_dir = output_dir or layout.CHUNK_DIR
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / f"{markdown_path.stem}-chunks.txt"

    # The scratch directory has to sit on the same filesystem as the
    # destination. os.replace is atomic, but only within one device, and in the
    # container /tmp and /app/src are different mounts: a default temp dir
    # fails with EXDEV. Keeping it inside output_dir keeps the rename atomic
    # rather than falling back to a non-atomic copy.
    with tempfile.TemporaryDirectory(
        dir=output_dir, prefix=".auto-embed-"
    ) as work_dir:
        try:
            result = subprocess.run(
                [
                    shutil.which("auto-embed") or "auto-embed",
                    "embed",
                    str(markdown_path.resolve()),
                    "--show-chunks",
                ],
                cwd=work_dir,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_SECONDS,
            )
        except FileNotFoundError as err:
            raise _unavailable("auto-embed is not installed or not on PATH") from err
        except subprocess.TimeoutExpired as err:
            raise _unavailable(f"auto-embed timed out on {markdown_path.name}") from err
        except OSError as err:
            raise _unavailable(
                f"could not run auto-embed on {markdown_path.name}: {err}"
            ) from err

        if result.returncode < 0:
            # Killed by a signal: the OOM killer, or a Node heap abort. That
            # says something about the machine, nothing about the page.
            raise _unavailable(
                f"auto-embed was killed by signal {-result.returncode} "
                f"on {markdown_path.name}"
            )

        if result.returncode != 0:
            # auto-embed ran and refused this content, and it will refuse the
            # same bytes again.
            log.error(
                "auto-embed failed on %s (exit %d): %s",
                markdown_path.name,
                result.returncode,
                result.stderr.strip()[:300],
            )
            return None

        reports = sorted(Path(work_dir).glob("*-chunks.txt"))
        if not reports:
            log.error("auto-embed produced no chunk report for %s", markdown_path.name)
            return None

        # Rename inside the run's own directory, so a reader either sees the
        # previous report or this one, never a half-copied file.
        os.replace(reports[0], destination)

    return destination


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("markdown", nargs="+", type=Path, help="extracted pages")
    parser.add_argument("--output-dir", type=Path, default=layout.CHUNK_DIR)
    args = parser.parse_args()

    written = []
    for markdown in args.markdown:
        try:
            path = chunk_file(markdown, args.output_dir)
        except ChunkerUnavailable as err:
            print(f"  could not chunk {markdown.name}: {err}")
            continue
        if path:
            written.append(path)
    print(f"\nchunked {len(written)} file(s) into {args.output_dir}")


if __name__ == "__main__":
    main()
