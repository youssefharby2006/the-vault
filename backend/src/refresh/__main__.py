"""Run a sweep by hand, without waiting for Saturday.

    python -m src.refresh --report          # did the weekend pass go well?
    python -m src.refresh --status
    python -m src.refresh --collection hubspot_docs --max-checks 20 --max-reindex 2
    python -m src.refresh                     # every configured collection

Useful for proving the pipeline works before trusting it to a schedule, and for
the deliberate full re-index that REFRESH_REINDEX_UNPRIMED describes.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from refresh import backfill, config, report as report_module, sweep  # noqa: E402


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s: %(message)s", stream=sys.stdout
    )

    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--collection", action="append", dest="collections")
    parser.add_argument("--max-checks", type=int, default=None)
    parser.add_argument("--max-reindex", type=int, default=None)
    parser.add_argument("--delay", type=float, default=None)
    parser.add_argument(
        "--status",
        action="store_true",
        help="Report what the inventory knows and change nothing.",
    )
    parser.add_argument(
        "--report",
        action="store_true",
        help="Did the last pass go well? Read-only, safe at any time.",
    )
    parser.add_argument(
        "--window-hours",
        type=int,
        default=report_module.DEFAULT_WINDOW_HOURS,
        help="How far back --report looks. Defaults to 72.",
    )
    arguments = parser.parse_args()

    collections = tuple(arguments.collections or config.COLLECTIONS)

    if arguments.report:
        print(report_module.render(arguments.window_hours))
        return 0

    if arguments.status:
        print(f"Window: {config.describe_window()}")
        for collection in collections:
            state = backfill.status(collection)
            print(f"\n{collection}")
            for key, value in state.items():
                print(f"  {key:16} {value}")
        return 0

    failed = False
    for collection in collections:
        report = sweep.refresh_collection(
            collection,
            max_checks=arguments.max_checks,
            max_reindex=arguments.max_reindex,
            delay=arguments.delay,
        )
        print(report.summary())
        for error in report.errors[:5]:
            print(f"  error: {error}")
        failed = failed or bool(report.errors)

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
