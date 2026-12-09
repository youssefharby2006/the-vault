"""Google files a task links to are indexed by the poll, when they can be read."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from attachments.fetch import CannotOpen
from attachments.model import ReferenceDiff
from clickup import config, sync
from clickup.model import Comment, Task
from clickup.sync import SyncReport
from documents.model import ParsedDocument
from ingestion_pipeline import inventory
from ingestion_pipeline.inventory import DocumentState
from test_clickup_model import task_payload

DOC = "https://docs.google.com/document/d/1abcDEF_ghi/edit?usp=sharing"
DOC_ID = "1abcDEF_ghi"
SHEET = "https://docs.google.com/spreadsheets/d/2xyz/edit"

CLIENT = SimpleNamespace(download_attachment=lambda task_id, attachment_id: b"")


@pytest.fixture(autouse=True)
def scope(monkeypatch):
    monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset())
    monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset())
    # The description is short on purpose, so the only document is the file.
    monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 10_000)
    monkeypatch.setattr(config, "INGEST_GOOGLE_FILES", True)
    monkeypatch.setattr(config, "SUPPORTED_EXTENSIONS", frozenset())


def task_with(description: str) -> Task:
    return Task.parse(task_payload(markdown_description=description))


def shared(text="Onboarding notes body"):
    return lambda reference: ParsedDocument(name="Doc", file_type="txt", content=text, metadata={})


class TestLinkedGoogleFiles:
    def test_a_shared_doc_is_indexed_as_its_own_document(self, monkeypatch):
        monkeypatch.setattr(sync, "fetch_reference", shared())
        task = task_with(f"see {DOC}")

        found = sync.documents_for(task, CLIENT, SyncReport())

        [doc] = found.documents
        assert doc.kind == "google"
        assert doc.source_url == f"{task.url}?google={DOC_ID}"
        assert "Onboarding notes body" in doc.markdown
        assert f"https://docs.google.com/document/d/{DOC_ID}" in doc.markdown, "the file's own link is in the text"
        assert doc.metadata["clickup_task_id"] == task.id
        assert doc.metadata["document_kind"] == "linked-google-file"
        assert found.settled and not found.retained

    def test_a_doc_linked_in_a_comment_is_indexed_too(self, monkeypatch):
        monkeypatch.setattr(sync, "fetch_reference", shared())
        comment = Comment(id="c1", text=f"draft here {DOC}", author="pc", posted_at=1)

        found = sync.documents_for(task_with(""), CLIENT, SyncReport(), comments=[comment])

        assert [d.kind for d in found.documents] == ["google"]

    def test_the_name_the_task_gives_the_link_goes_into_the_doc(self, monkeypatch):
        """So a question asking for "the shared reference doc" can find the
        doc's own chunks, not just the description that names it."""
        monkeypatch.setattr(sync, "fetch_reference", shared())
        task = task_with(f"## Links\n\n- Shared reference doc: {DOC}")

        [doc] = sync.documents_for(task, CLIENT, SyncReport()).documents

        assert "Linked file: Shared reference doc (" in doc.markdown
        assert doc.title == "Shared reference doc"

    def test_a_link_in_a_comment_takes_its_name_from_the_comment(self, monkeypatch):
        monkeypatch.setattr(sync, "fetch_reference", shared())
        comment = Comment(id="c1", text=f"Kickoff deck notes: {DOC}", author="pc", posted_at=1)

        [doc] = sync.documents_for(task_with(""), CLIENT, SyncReport(), comments=[comment]).documents

        assert doc.title == "Kickoff deck notes"

    def test_a_bare_link_keeps_the_header_as_it_was(self, monkeypatch):
        monkeypatch.setattr(sync, "fetch_reference", shared())
        [doc] = sync.documents_for(task_with(f"see {DOC}"), CLIENT, SyncReport()).documents

        assert "Linked file: https://docs.google.com/document/d/" in doc.markdown
        assert doc.title != "see"

    def test_a_private_doc_is_skipped_counted_and_kept(self, monkeypatch):
        def private(reference):
            raise CannotOpen("requires Google sign-in")

        monkeypatch.setattr(sync, "fetch_reference", private)
        task = task_with(DOC)
        report = SyncReport()

        found = sync.documents_for(task, CLIENT, report)

        assert found.documents == [] and found.settled is True
        assert report.files_skipped == 1 and "sign-in" in report.file_skips[0]
        assert found.retained == {f"{task.url}?google={DOC_ID}"}

    def test_an_outage_is_not_a_verdict(self, monkeypatch):
        def down(reference):
            raise CannotOpen("could not be fetched (HTTP 503)", transient=True)

        monkeypatch.setattr(sync, "fetch_reference", down)
        report = SyncReport()

        found = sync.documents_for(task_with(DOC), CLIENT, report)

        assert found.settled is False, "the cursor must not pass a file nobody could reach"
        assert report.files_skipped == 0 and report.errors

    def test_a_sheet_is_referenced_not_fetched(self, monkeypatch):
        monkeypatch.setattr(sync, "fetch_reference", lambda reference: pytest.fail("a sheet must not be fetched"))
        found = sync.documents_for(task_with(SHEET), CLIENT, SyncReport())
        assert found.documents == []

    def test_switched_off_nothing_is_fetched(self, monkeypatch):
        monkeypatch.setattr(config, "INGEST_GOOGLE_FILES", False)
        monkeypatch.setattr(sync, "fetch_reference", lambda reference: pytest.fail("switched off"))
        assert sync.documents_for(task_with(DOC), CLIENT, SyncReport()).documents == []

    def test_a_doc_over_the_ceiling_is_skipped_and_kept(self, monkeypatch):
        monkeypatch.setattr(config, "MAX_DOCUMENT_CHARS", 10)
        monkeypatch.setattr(sync, "fetch_reference", shared("x" * 11))
        task = task_with(DOC)
        report = SyncReport()

        found = sync.documents_for(task, CLIENT, report)

        assert found.documents == [] and report.files_skipped == 1
        assert found.retained == {f"{task.url}?google={DOC_ID}"}


class TestRetainedDocumentsSurviveThePrune:
    def test_process_task_keeps_what_the_task_still_carries(self, monkeypatch):
        """A description over the ceiling is not indexed this pass, and the
        prune must not read that as the task having withdrawn it."""
        monkeypatch.setattr(config, "MAX_DOCUMENT_CHARS", 10)
        monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 0)
        monkeypatch.setattr(config, "INGEST_GOOGLE_FILES", False)
        task = Task.parse(task_payload(markdown_description="x" * 11))
        client = SimpleNamespace(get_task=lambda task_id: task, comments_for=lambda task_id: [])
        monkeypatch.setattr(sync, "_comments_for_task", lambda *a, **k: ([], True))
        monkeypatch.setattr(sync, "ingest_comments", lambda *a, **k: True)
        monkeypatch.setattr(sync, "sync_task_references", lambda task, comments: ReferenceDiff())
        seen = {}
        monkeypatch.setattr(
            sync, "prune_removed_documents",
            lambda t, expected, report: seen.update(expected=set(expected)) or True,
        )

        settled = sync.process_task(task, client, SyncReport())

        assert settled is True
        assert seen["expected"] == {task.url}

    def test_the_log_names_the_task_by_id_only(self, monkeypatch, caplog):
        """FR-30: a task's name is routinely the client's."""
        monkeypatch.setattr(config, "MAX_DOCUMENT_CHARS", 10)
        monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 0)
        monkeypatch.setattr(config, "INGEST_GOOGLE_FILES", False)
        task = Task.parse(task_payload(markdown_description="x" * 11))
        client = SimpleNamespace(get_task=lambda task_id: task)
        monkeypatch.setattr(sync, "_comments_for_task", lambda *a, **k: ([], True))
        monkeypatch.setattr(sync, "ingest_comments", lambda *a, **k: True)
        monkeypatch.setattr(sync, "sync_task_references", lambda task, comments: ReferenceDiff())
        monkeypatch.setattr(sync, "prune_removed_documents", lambda *a, **k: True)
        caplog.set_level(logging.INFO, logger="clickup.sync")

        sync.process_task(task, client, SyncReport())

        [line] = [r.getMessage() for r in caplog.records if "nothing indexable" in r.getMessage()]
        assert line == f"nothing indexable on {task.id}"


class TestAnUnreadableThreadPrunesNothing:
    def test_a_doc_linked_from_a_comment_survives_a_failed_comment_read(self, monkeypatch):
        """FR-25. The thread could not be read, so the files linked from it are
        unknown this pass, and the prune must not read that as them removed."""
        monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 0)
        monkeypatch.setattr(sync, "fetch_reference", shared())
        task = task_with("The description is a document of its own.")
        client = SimpleNamespace(get_task=lambda task_id: task)
        linked = f"{task.url}?google={DOC_ID}"
        monkeypatch.setattr(sync, "_comments_for_task", lambda *a, **k: (None, False))
        monkeypatch.setattr(sync, "sync_task_references", lambda task, comments: ReferenceDiff())
        monkeypatch.setattr(
            sync, "ingest_document", lambda document, **k: (sync.Outcome.UNCHANGED, 0)
        )
        monkeypatch.setattr(
            inventory, "documents_by_metadata",
            lambda *a, **k: [DocumentState(
                collection=config.COLLECTION, source_path=linked, document_key="k",
                content_hash="h", chunk_count=1,
                metadata={"clickup_task_id": task.id, "found_in": "comment"},
            )],
        )
        deleted: list[str] = []
        monkeypatch.setattr(
            sync, "delete_source", lambda dsn, collection, path: deleted.append(path) or 1
        )
        monkeypatch.setattr(inventory, "forget", lambda *a, **k: None)

        assert sync.process_task(task, client, SyncReport()) is False
        assert deleted == [], "a doc the task may still carry was deleted"
