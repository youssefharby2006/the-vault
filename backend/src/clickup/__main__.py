"""Run the ClickUp sync by hand.

    python -m src.clickup                       # one normal poll
    python -m src.clickup --full                # every finished task
    python -m src.clickup --full --max-ingests 100
    python -m src.clickup --cleanup             # remove what ClickUp no longer has

Exists for the same reason `refresh/__main__.py` does: the package layout is
flat under `src/`, so `clickup.sync` cannot import its siblings until `src` is
on the path, and that has to happen before the module body runs.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from clickup.sync import main  # noqa: E402

if __name__ == "__main__":
    main()
