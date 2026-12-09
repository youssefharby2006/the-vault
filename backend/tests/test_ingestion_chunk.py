"""What chunk_file does when auto-embed does not cooperate.

Chunking shells out to a Node CLI, so the whole pipeline depends on a
subprocess that can be missing, hang, be killed, or refuse the page. Those are
two different answers. A refusal, or a clean exit with no report, is a verdict
on the page: None, and every caller leaves the existing index alone. A chunker
that could not run to the end says nothing about the page, so it raises
ChunkerUnavailable and the ClickUp poll counts the document as failed, which
freezes its cursor instead of skipping past work it never did.
"""

from __future__ import annotations

import subprocess

import pytest

from clickup.model import VaultDocument
from clickup.sync import ingest_document
from ingestion_pipeline import chunk as chunk_module
from ingestion_pipeline import document as layout
from ingestion_pipeline import inventory
from ingestion_pipeline.chunk import ChunkerUnavailable, chunk_file


@pytest.fixture
def page(tmp_path):
    path = tmp_path / "page.md"
    path.write_text("# Title\n\nSome body text.\n")
    return path


@pytest.fixture
def out(tmp_path):
    return tmp_path / "chunks"


def stub_run(monkeypatch, behaviour):
    def run(*args, **kwargs):
        if isinstance(behaviour, BaseException):
            raise behaviour
        return behaviour
    monkeypatch.setattr(chunk_module.subprocess, "run", run)


class Completed:
    def __init__(self, returncode=0, stderr="", stdout=""):
        self.returncode = returncode
        self.stderr = stderr
        self.stdout = stdout


class TestTheChunkerCannotRun:
    def test_auto_embed_missing_from_path(self, page, out, monkeypatch, caplog):
        stub_run(monkeypatch, FileNotFoundError("auto-embed"))
        with caplog.at_level("ERROR"), pytest.raises(ChunkerUnavailable):
            chunk_file(page, out)
        assert "not installed" in caplog.text

    def test_auto_embed_hanging(self, page, out, monkeypatch, caplog):
        """The timeout exists because a hang here would hold the document lock
        for its whole stale window, not just this document's turn."""
        stub_run(monkeypatch, subprocess.TimeoutExpired("auto-embed", 300))
        with caplog.at_level("ERROR"), pytest.raises(ChunkerUnavailable):
            chunk_file(page, out)
        assert "timed out" in caplog.text

    def test_the_process_cannot_be_started_at_all(self, page, out, monkeypatch, caplog):
        stub_run(monkeypatch, OSError("Exec format error"))
        with caplog.at_level("ERROR"), pytest.raises(ChunkerUnavailable):
            chunk_file(page, out)
        assert "could not run" in caplog.text

    def test_killed_by_a_signal(self, page, out, monkeypatch, caplog):
        """An OOM kill says something about the machine, not the page."""
        stub_run(monkeypatch, Completed(returncode=-9))
        with caplog.at_level("ERROR"), pytest.raises(ChunkerUnavailable):
            chunk_file(page, out)
        assert "signal 9" in caplog.text


class TestTheChunkerRanAndGaveNothing:
    def test_a_nonzero_exit_reports_what_the_tool_said(
        self, page, out, monkeypatch, caplog
    ):
        """auto-embed refused this content. It will refuse the same bytes again,
        so it is a permanent skip and not a reason to freeze a cursor."""
        stub_run(monkeypatch, Completed(returncode=2, stderr="unsupported syntax"))
        with caplog.at_level("ERROR"):
            assert chunk_file(page, out) is None
        assert "unsupported syntax" in caplog.text

    def test_a_clean_exit_that_produced_no_report(
        self, page, out, monkeypatch, caplog
    ):
        """Exit zero and nothing written. Trusting the return code alone would
        return a path to a file that is not there."""
        stub_run(monkeypatch, Completed(returncode=0))
        with caplog.at_level("ERROR"):
            assert chunk_file(page, out) is None
        assert "no chunk report" in caplog.text


class TestCleanUp:
    def test_no_scratch_directory_survives_a_failure(self, page, out, monkeypatch):
        """The private work directory sits inside the output directory so the
        final rename stays atomic. It must not be left behind."""
        stub_run(monkeypatch, FileNotFoundError("auto-embed"))
        with pytest.raises(ChunkerUnavailable):
            chunk_file(page, out)
        assert list(out.iterdir()) == []


class TestTheClickUpPoll:
    """What the split is for. A missing chunker used to come back as None,
    which the poll read as a document that produces nothing: SKIPPED, which is
    settled, so the cursor moved past it and nothing ever came back for it."""

    @pytest.fixture
    def sandbox(self, tmp_path, monkeypatch):
        for name in ("FETCHED_DIR", "CHUNK_DIR", "EMBEDDED_DIR", "LOCK_DIR"):
            target = tmp_path / name.lower()
            target.mkdir()
            monkeypatch.setattr(layout, name, target)
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)

    def test_a_missing_chunker_fails_the_document_instead_of_skipping_it(
        self, sandbox, monkeypatch
    ):
        stub_run(monkeypatch, FileNotFoundError("auto-embed"))
        document = VaultDocument(
            key="clickup_post-campaign-report_868jzjurj_description",
            source_url="https://app.clickup.com/t/868jzjurj",
            title="Produce Post-Campaign Report",
            markdown="# Produce Post-Campaign Report\n\nPull every metric.\n",
            task_id="868jzjurj",
            kind="description",
        )
        with pytest.raises(ChunkerUnavailable):
            ingest_document(document)


def test_resolves_the_installed_npm_launcher(page, out, monkeypatch):
    seen = []
    monkeypatch.setattr(chunk_module.shutil, "which", lambda name: "/tools/auto-embed.cmd")
    def run(command, **kwargs):
        seen.append(command)
        return Completed(returncode=0)
    monkeypatch.setattr(chunk_module.subprocess, "run", run)
    chunk_file(page, out)
    assert seen[0][0] == "/tools/auto-embed.cmd"
