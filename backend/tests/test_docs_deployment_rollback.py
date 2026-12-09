"""Exercise the actual Bash deployment control flow with real PostgreSQL.

Only host services, builds, and Docker transport are replaced. The deployment
driver's activation, schema compatibility SQL, and rollback branches run intact.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import psycopg
import pytest

from db.migrate import apply_schema
from test_docs_migration import database as database, insert_chunk, legacy_table


pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="deployment driver integration requires Linux/Bash",
)


@pytest.fixture
def deployment(tmp_path, database):
    releases = tmp_path / "releases"
    old = releases / ("a" * 40)
    new = releases / ("b" * 40)
    for release, schema in (
        (old, "clickup_chunks.sql"), (new, "internal_document_chunks.sql"),
    ):
        directory = release / "backend/src/db"
        directory.mkdir(parents=True)
        (directory / schema).touch()
        (directory / "chunks.sql").touch()
        (release / ".complete").touch()
        (release / "compose.server.yml").touch()
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "previous-release").write_text(str(old))
    env_file = tmp_path / "env"
    env_file.write_text("POSTGRES_USER=test\nPOSTGRES_DB=test\n")
    with psycopg.connect(database) as conn:
        legacy_table(conn)
        insert_chunk(conn, "clickup_chunks", "clickup_internal")
        insert_chunk(conn, "clickup_chunks", "notion_internal")

    # Called by the fake Docker transport and systemd service. Actual SQL and
    # startup schemas execute against this test's disposable database.
    runner = tmp_path / "database_runner.py"
    runner.write_text('''import os
import sys
from pathlib import Path
import psycopg
from db.migrate import apply_schema

dsn = os.environ["TEST_ROLLBACK_DSN"]
if sys.argv[1] == "sql":
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sys.stdin.read())
else:
    release = Path(sys.argv[2])
    if (release / "backend/src/db/internal_document_chunks.sql").exists():
        apply_schema(dsn)
        table = "internal_document_chunks"
    else:
        table = "clickup_chunks"
        with psycopg.connect(dsn) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS clickup_chunks (LIKE document_chunks INCLUDING ALL)")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM " + table).fetchone()[0] == 2
''')
    source = Path(__file__).resolve().parents[2] / "ops/deploy.sh"
    definitions, main = source.read_text().split("\npreflight\n", 1)
    overrides = r'''
APP_DIR="$TEST_ROOT"
REPO_DIR="$TEST_ROOT"
RELEASES="$TEST_ROOT/releases"
SHARED="$TEST_ROOT/shared"
CURRENT="$TEST_ROOT/current"
ENV_FILE="$TEST_ROOT/env"
preflight() { :; }
validate_release() { :; }
build_release() { :; }
run_migrations() { :; }
record_versions() { :; }
prune_releases() { :; }
timeout() { echo 0; }
git() {
    if [[ "$*" == *rev-parse* ]]; then
        echo "$TEST_TARGET"
    fi
}
docker() {
    if [[ "$*" == *" psql "* ]]; then
        "$TEST_PYTHON" "$TEST_RUNNER" sql
    fi
}
sudo() {
    if [[ "$1" == systemctl ]]; then
        shift
        systemctl "$@"
    fi
}
systemctl() {
    case "$1" in
        cat) return 1 ;;
        stop) echo stop >> "$TEST_ROOT/events" ;;
        restart)
            echo "start:$(basename "$(readlink -f "$CURRENT")")" >> "$TEST_ROOT/events"
            "$TEST_PYTHON" "$TEST_RUNNER" start "$(readlink -f "$CURRENT")"
            ;;
    esac
}
health_ok() {
    [[ "$(readlink -f "$CURRENT")" == "$RELEASES/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" ]]
}
'''
    script = tmp_path / "deploy-test.sh"
    script.write_text(definitions + overrides + "\npreflight\n" + main)
    environment = dict(os.environ)
    environment.update({
        "TEST_ROOT": str(tmp_path), "TEST_ROLLBACK_DSN": database,
        "TEST_PYTHON": sys.executable, "TEST_RUNNER": str(runner),
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
    })

    def run(mode):
        if mode in {"automatic", "legacy"}:
            if not (tmp_path / "current").exists():
                (tmp_path / "current").symlink_to(old)
            environment["TEST_TARGET"] = new.name if mode == "automatic" else old.name
            arguments = ["feature"]
        else:
            apply_schema(database)
            (tmp_path / "current").symlink_to(new)
            environment["TEST_TARGET"] = old.name
            arguments = ["--rollback"] if mode == "manual" else [old.name]
        return subprocess.run(
            ["bash", str(script), *arguments], env=environment,
            text=True, capture_output=True, timeout=30,
        )

    return run, tmp_path, old, new


@pytest.mark.parametrize("mode", ["automatic", "manual", "older_commit"])
def test_rollback_restores_rows_before_starting_old_api(deployment, database, mode):
    run, root, old, new = deployment
    with psycopg.connect(database) as conn:
        original = conn.execute("SELECT collection, content, embedding::text, created_at, updated_at FROM clickup_chunks ORDER BY collection").fetchall()
    result = run(mode)
    assert result.returncode == (1 if mode == "automatic" else 0), result.stdout + result.stderr
    assert (root / "current").resolve() == old
    events = (root / "events").read_text().splitlines()
    expected = ["stop", f"start:{old.name}"]
    if mode == "automatic":
        expected = ["stop", f"start:{new.name}", *expected]
    assert events == expected
    with psycopg.connect(database) as conn:
        assert conn.execute("SELECT to_regclass('internal_document_chunks')").fetchone() == (None,)
        assert conn.execute("SELECT collection, content, embedding::text, created_at, updated_at FROM clickup_chunks ORDER BY collection").fetchall() == original
        assert conn.execute("SELECT source_pipeline FROM clickup_chunks ORDER BY collection").fetchall() == [
            ("clickup",), ("notion",),
        ]
        conn.execute("DELETE FROM clickup_chunks WHERE collection = 'notion_internal'")
        insert_chunk(conn, "clickup_chunks", "notion_internal")
    apply_schema(database)
    with psycopg.connect(database) as conn:
        assert conn.execute("SELECT source_pipeline FROM internal_document_chunks ORDER BY collection").fetchall() == [
            ("clickup",), ("notion",),
        ]


def test_repeated_legacy_deploy_leaves_existing_schema_and_data_unchanged(deployment, database):
    run, _, _, _ = deployment
    for _ in range(2):
        result = run("legacy")
        assert result.returncode == 0, result.stdout + result.stderr
    with psycopg.connect(database) as conn:
        assert conn.execute("SELECT count(*) FROM clickup_chunks").fetchone() == (2,)
        assert conn.execute("SELECT to_regclass('internal_document_chunks')").fetchone() == (None,)
        assert conn.execute("""SELECT count(*) FROM information_schema.columns
            WHERE table_name = 'clickup_chunks' AND column_name = 'source_pipeline'""").fetchone() == (0,)


def test_conflicting_tables_stop_rollback_without_starting_old_api(deployment, database):
    run, root, _, new = deployment
    apply_schema(database)
    with psycopg.connect(database) as conn:
        legacy_table(conn)
        insert_chunk(conn, "clickup_chunks", "clickup_internal")
    # The runner normally upgrades before a manual rollback. Already in the
    # conflict state, call the assembled driver directly to preserve both stores.
    environment = dict(os.environ)
    environment.update({
        "TEST_ROOT": str(root), "TEST_ROLLBACK_DSN": database,
        "TEST_PYTHON": sys.executable, "TEST_RUNNER": str(root / "database_runner.py"),
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
    })
    (root / "current").symlink_to(new)
    result = subprocess.run(
        ["bash", str(root / "deploy-test.sh"), "--rollback"],
        env=environment, text=True, capture_output=True, timeout=30,
    )
    assert result.returncode != 0
    assert "Both document tables exist" in result.stderr
    assert (root / "events").read_text().splitlines() == ["stop"]
    assert (root / "current").resolve() == new
    with psycopg.connect(database) as conn:
        assert conn.execute("SELECT count(*) FROM clickup_chunks").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM internal_document_chunks").fetchone() == (2,)
