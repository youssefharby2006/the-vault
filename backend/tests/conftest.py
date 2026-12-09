"""Put `src` on the path for the whole suite.

The application is laid out with its packages under `src/` and imported as
`proposal.export` rather than `src.proposal.export`, because that is how it is
imported at runtime: uvicorn is started with `--app-dir src`. Without this,
running the documented command from `backend/` collects nothing, and every test
module fails on its first import.

A conftest rather than an environment variable, so the command in the README
works as written rather than working only for whoever remembers the variable.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# The sanitization gate defaults to the encoder when its weights are on the
# machine. That is right for a deployment and wrong for a test suite: it makes
# a unit test load half a gigabyte of weights, and it makes the suite behave
# differently depending on whether somebody has run `uv pip install gliner`.
#
# So the tests pin the generative path, which needs no weights because every
# test supplies a fake model server. The encoder is measured where it should
# be, in bench/detector_recall.py against planted names.
os.environ.setdefault("SANITIZER_DETECTOR", "generative")

SRC = Path(__file__).resolve().parent.parent / "src"

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
