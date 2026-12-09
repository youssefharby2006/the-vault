"""Run the Notion sync by hand.

    python -m src.notion                          # one normal poll
    python -m src.notion --full                   # every page, not only since the cursor
    python -m src.notion --cleanup                # remove what Notion no longer has
    python -m src.notion --from-export DIR        # ingest a folder of exported pages

Exists for the same reason `clickup/__main__.py` does: the package layout is
flat under `src/`, so `notion.sync` cannot import its siblings until `src` is
on the path, and that has to happen before the module body runs.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from notion.sync import main  # noqa: E402

if __name__ == "__main__":
    main()
