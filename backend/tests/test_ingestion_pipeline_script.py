"""Run the ingestion pipeline's own suite, so CI covers it too.

`src/ingestion_pipeline/test_ingestion_pipeline.py` is 94 behavioural checks
written alongside the pipeline rewrite. It sits under `src/`, and both
`testpaths` and the CI command point at `tests/`, so it had never run
automatically: it passed or failed only when somebody ran it by hand.

It is a script rather than a module of test functions, so its checks execute on
import. Collecting it directly would run everything during collection and turn
any failure into a collection error instead of a failing test. Running it as a
subprocess keeps its output intact and its exit code meaningful, without
rewriting 700 lines.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"


def test_the_ingestion_pipeline_suite_passes():
    result = subprocess.run(
        [sys.executable, "-m", "ingestion_pipeline.test_ingestion_pipeline"],
        cwd=SRC,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=600,
        # No database, deliberately. The suite fakes every stage that would
        # reach one, and this is what keeps it that way: an unreachable DSN
        # here means a future edit that writes for real fails this test rather
        # than quietly filling somebody's inventory with x.test rows.
        env={
            # Windows needs SystemRoot to initialize the socket provider, and
            # SystemDrive for its shell caches: without it, Windows expands
            # `%SystemDrive%` literally and writes ProgramData cache files
            # into a `%SystemDrive%` directory under the cwd, backend/src.
            # Carry only OS essentials; never inherit application credentials.
            **{key: os.environ[key]
               for key in ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP")
               if key in os.environ},
            "PATH": os.defpath,
            "PYTHONUTF8": "1",
            "DATABASE_URL": "postgresql://x@127.0.0.1:9/x",
        },
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-2000:]
    assert "all checks passed" in result.stdout
