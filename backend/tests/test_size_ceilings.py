"""Sizes are capped, from a benchmark; counts are not.

Measured 2026-09-07 on the Intel development Mac, CPU only: embedding about
3 s per 1,000 characters, the attachment reader one to four minutes per
5,000-character window. The defaults below follow from those two numbers.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from attachments import config as attachments_config
from attachments.fetch import within_ceiling
from clickup import config, sync
from clickup.documents import description_document, eligible_attachments
from clickup.model import Task
from clickup.sync import SyncReport
from documents.model import ParsedDocument
from ingestion_pipeline import inventory
from LLM.model import Evidence
from orchestration.nodes.answer_from_attachments import AnswerFromAttachmentsNode
from test_clickup_model import task_payload


class TestDefaults:
    def test_sizes_have_defaults_and_counts_do_not(self):
        assert config.MAX_ATTACHMENT_BYTES == 25 * 1024 * 1024
        assert config.MAX_DOCUMENT_CHARS == 500_000
        assert attachments_config.MAX_BYTES == 25 * 1024 * 1024
        assert attachments_config.MAX_CHARS == 200_000
        # Counts stay unbounded on purpose.
        assert config.MAX_TASKS_PER_POLL == 0
        assert config.MAX_INGESTS_PER_POLL == 0
        assert config.MAX_REMOVALS_PER_POLL == 0
        assert config.COMMENT_RECHECK_PER_POLL == 0


def upload(identifier="a1", size=1000, title="report.pdf", extension="pdf"):
    return {"id": identifier, "title": title, "extension": extension, "size": size,
            "url": f"https://files.example/{identifier}"}


class TestUploadsAreCountedWhenSkipped:
    @pytest.fixture(autouse=True)
    def scope(self, monkeypatch):
        monkeypatch.setattr(config, "SUPPORTED_EXTENSIONS", frozenset({"pdf", "txt"}))
        monkeypatch.setattr(config, "MAX_ATTACHMENT_BYTES", 1000)

    def test_a_type_that_is_referenced_instead_is_not_a_skip(self, monkeypatch):
        """An .xlsx goes to the reference table, where /attachment opens it.

        Counting it would bury the over-size and malformed files that are real
        losses under every spreadsheet anybody ever attached.
        """
        monkeypatch.setattr(attachments_config, "ENABLED", True)
        task = Task.parse(task_payload(attachments=[upload(title="data.xlsx", extension="xlsx")]))
        report = SyncReport()

        assert eligible_attachments(task, report) == []
        assert report.files_skipped == 0
        assert "files skipped" not in report.summary()

    def test_with_references_off_nothing_holds_a_readable_type_and_it_is_counted(self, monkeypatch):
        """No second destination, so it really is lost and the report says so."""
        monkeypatch.setattr(attachments_config, "ENABLED", False)
        task = Task.parse(task_payload(attachments=[upload(title="data.xlsx", extension="xlsx")]))
        report = SyncReport()

        assert eligible_attachments(task, report) == []
        assert report.files_skipped == 1
        assert "references are off" in report.file_skips[0]
        assert "files skipped: 1" in report.summary()

    def test_a_type_nothing_can_read_is_counted_and_named(self, monkeypatch):
        """A .png is neither indexed nor referenced: a row that refuses every
        time it is asked is noise in a table whose purpose is opening files."""
        monkeypatch.setattr(attachments_config, "ENABLED", True)
        task = Task.parse(task_payload(attachments=[upload(title="shot.png", extension="png")]))
        report = SyncReport()

        assert eligible_attachments(task, report) == []
        assert report.files_skipped == 1
        assert "nothing can read a .png" in report.file_skips[0]
        assert "files skipped: 1" in report.summary()

    def test_a_file_over_the_byte_ceiling_is_counted(self):
        task = Task.parse(task_payload(attachments=[upload(size=1001)]))
        report = SyncReport()
        assert eligible_attachments(task, report) == []
        assert report.files_skipped == 1 and "byte ceiling" in report.file_skips[0]

    def test_a_file_within_the_ceiling_is_kept(self):
        task = Task.parse(task_payload(attachments=[upload(size=1000)]))
        report = SyncReport()
        assert [a.id for a in eligible_attachments(task, report)] == ["a1"]
        assert report.files_skipped == 0

    def test_without_a_report_nothing_breaks(self):
        task = Task.parse(task_payload(attachments=[upload(title="x.rtf", extension="rtf")]))
        assert eligible_attachments(task) == []


class TestParsedTextCeiling:
    def test_a_description_over_the_ceiling_is_skipped_and_counted(self, monkeypatch):
        monkeypatch.setattr(config, "MAX_DOCUMENT_CHARS", 100)
        monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 0)
        task = Task.parse(task_payload(markdown_description="x" * 101))
        report = SyncReport()
        assert description_document(task, report=report) is None
        assert report.files_skipped == 1 and "character ceiling" in report.file_skips[0]
        assert description_document(Task.parse(task_payload(markdown_description="x" * 100))) is not None

    def test_an_upload_whose_text_is_over_the_ceiling_is_skipped_after_parsing(self, monkeypatch):
        """Known only after parsing: a small PDF can hold a great deal of text."""
        monkeypatch.setattr(config, "MAX_DOCUMENT_CHARS", 1000)
        monkeypatch.setattr(config, "SUPPORTED_EXTENSIONS", frozenset({"txt"}))
        monkeypatch.setattr(config, "MAX_ATTACHMENT_BYTES", 0)
        monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 10_000)
        monkeypatch.setattr(sync, "to_markdown", lambda data, extension, filename: "y" * 1001)
        client = SimpleNamespace(download_attachment=lambda task_id, attachment_id: b"bytes")
        task = Task.parse(task_payload(attachments=[upload(title="notes.txt", extension="txt", size=5)]))
        report = SyncReport()

        found = sync.documents_for(task, client, report)
        documents, settled = found.documents, found.settled

        assert documents == [] and settled is True, "the same size next poll; nothing to retry"
        assert report.files_skipped == 1 and "1,001 characters" in report.file_skips[0]

    def test_an_unreadable_upload_is_counted_too(self, monkeypatch):
        """The renamed .docx that failed its header check was in the log only."""
        from clickup.readers import UnreadableDocument

        monkeypatch.setattr(config, "SUPPORTED_EXTENSIONS", frozenset({"docx"}))
        monkeypatch.setattr(config, "MAX_ATTACHMENT_BYTES", 0)
        monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 10_000)

        def unreadable(data, extension, filename):
            raise UnreadableDocument("content is not a .docx: header does not match")

        monkeypatch.setattr(sync, "to_markdown", unreadable)
        client = SimpleNamespace(download_attachment=lambda task_id, attachment_id: b"bytes")
        task = Task.parse(task_payload(attachments=[upload(title="README.docx", extension="docx", size=5)]))
        report = SyncReport()

        found = sync.documents_for(task, client, report)
        documents, settled = found.documents, found.settled

        assert documents == [] and settled is True
        assert report.files_skipped == 1 and "?attachment=" in report.file_skips[0]
        assert "README.docx" not in report.file_skips[0], "identifiers only (FR-30)"

    def test_a_thread_over_the_ceiling_is_left_as_last_indexed(self, monkeypatch):
        monkeypatch.setattr(config, "COMMENTS_ENABLED", True)
        monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset())
        monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset())
        monkeypatch.setattr(config, "MAX_DOCUMENT_CHARS", 50)
        monkeypatch.setattr(sync, "comment_document",
                            lambda task, comments, parent_name="": SimpleNamespace(markdown="z" * 51))
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: pytest.fail("must stop before the index"))
        task = Task.parse(task_payload())
        report = SyncReport()

        settled = sync.ingest_comments(task, client=None, report=report, comments=[object()])

        assert settled is True
        assert report.files_skipped == 1 and "comments" in report.file_skips[0]

    def test_zero_is_no_ceiling(self, monkeypatch):
        monkeypatch.setattr(config, "MAX_DOCUMENT_CHARS", 0)
        monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 0)
        assert description_document(Task.parse(task_payload(markdown_description="x" * 10_000))) is not None


class TestReadingCeiling:
    def doc(self, chars):
        return ParsedDocument(name="big.txt", file_type="txt", content="a" * chars, metadata={"k": "v"})

    def test_a_long_document_is_cut_and_remembers_its_length(self, monkeypatch):
        monkeypatch.setattr(attachments_config, "MAX_CHARS", 100)
        cut = within_ceiling(self.doc(250))
        assert len(cut.content) == 100
        assert cut.metadata == {"k": "v", "truncated_from": 250}

    def test_a_document_within_the_ceiling_is_untouched(self, monkeypatch):
        monkeypatch.setattr(attachments_config, "MAX_CHARS", 100)
        original = self.doc(100)
        assert within_ceiling(original) is original

    def test_zero_is_no_ceiling(self, monkeypatch):
        monkeypatch.setattr(attachments_config, "MAX_CHARS", 0)
        original = self.doc(1_000_000)
        assert within_ceiling(original) is original

    def test_the_answer_says_how_much_went_unread(self):
        class Writer:
            def stream_answer(self, question, evidence, history=None, *, first_marker=1, markers=None, max_tokens=None, extra_rules=None):
                yield "Fine."

        out = AnswerFromAttachmentsNode(Writer()).run({
            "question": "q",
            "evidence": [Evidence(source="internal", title="t", url="https://u", text="x")],
            "attachment_failures": [],
            "attachment_partials": [{"label": "big.pdf", "url": "https://u", "read_chars": 200000, "total_chars": 612000}],
            "attachments_read": 1,
        })
        assert out["final_answer"].startswith("Fine.")
        assert "Read in part:" in out["final_answer"]
        assert "big.pdf: the first 200,000 of 612,000 characters; the rest was not read" in out["final_answer"]


class TestAVerdictIsNotAnError:
    """`errors` means something went wrong and someone should look. A file that
    can never be read is a verdict: it belongs in the skip count with its
    reason, and nowhere else, or a scanned PDF alerts on every poll forever."""

    def test_an_unreadable_upload_is_counted_but_not_an_error(self, monkeypatch):
        task = Task.parse(task_payload(attachments=[upload(title="scan.pdf", extension="pdf")]))
        report = SyncReport()

        class Client:
            def download_attachment(self, task_id, attachment_id, **kwargs):
                return b"%PDF-1.4 no text in here at all"

        monkeypatch.setattr(
            sync, "to_markdown",
            lambda *a, **k: (_ for _ in ()).throw(sync.UnreadableDocument("parsed to no text at all")),
        )

        sync.documents_for(task, Client(), report)

        assert report.files_skipped == 1
        assert "parsed to no text at all" in report.file_skips[0]
        assert report.errors == [], "a verdict is not something to investigate"

    def test_a_download_that_failed_is_still_an_error(self, monkeypatch):
        """The distinction only means anything if the other side still holds."""
        task = Task.parse(task_payload(attachments=[upload(title="report.pdf", extension="pdf")]))
        report = SyncReport()

        class Client:
            def download_attachment(self, task_id, attachment_id, **kwargs):
                raise RuntimeError("connection reset")

        sync.documents_for(task, Client(), report)

        assert report.errors and "download failed" in report.errors[0]

    def test_a_stop_while_downloading_is_unsettled_and_not_an_error(self):
        from clickup.client import ClickUpStopped

        task = Task.parse(task_payload(attachments=[upload(title="report.pdf", extension="pdf")]))
        report = SyncReport()

        class Client:
            def download_attachment(self, task_id, attachment_id, **kwargs):
                raise ClickUpStopped("stopped while waiting to call ClickUp")

        found = sync.documents_for(task, Client(), report)

        assert found.settled is False
        assert report.errors == [], "shutting down is not something to investigate"

    def test_a_failed_download_names_no_file_and_no_link(self, caplog):
        """FR-30. An HTTP error's text is the signed download link and the
        title is often the client's name; the status code is what is needed."""
        import httpx

        signed = "https://t.clickup-attachments.com/abc/Acme%20budget.pdf?Expires=1&Signature=s3cr3t"
        task = Task.parse(task_payload(attachments=[upload(title="Acme budget.pdf", extension="pdf")]))
        report = SyncReport()

        class Client:
            def download_attachment(self, task_id, attachment_id, **kwargs):
                request = httpx.Request("GET", signed)
                raise httpx.HTTPStatusError(
                    f"Client error '403 Forbidden' for url '{signed}'",
                    request=request, response=httpx.Response(403, request=request),
                )

        caplog.set_level(logging.WARNING, logger="clickup.sync")
        sync.documents_for(task, Client(), report)

        [message] = report.errors
        assert "download failed" in message and "HTTP 403" in message
        assert f"{task.url}?attachment=a1" in message
        for leak in ("Acme budget", "Signature", signed):
            assert leak not in message and leak not in caplog.text


class TestAnAttachmentWithNoLink:
    """ClickUp occasionally lists a file with no download url. There is nothing
    to fetch, and the rest of the task still has to be indexed."""

    def test_it_is_skipped_by_id_and_the_others_are_kept(self):
        task = Task.parse(task_payload(attachments=[
            {"id": "a1", "title": "no-link.pdf", "extension": "pdf", "size": 100, "url": ""},
            {"id": "a2", "title": "fine.pdf", "extension": "pdf", "size": 100,
             "url": "https://files.example/a2"},
        ]))
        report = SyncReport()

        kept = eligible_attachments(task, report)

        assert [a.title for a in kept] == ["fine.pdf"], "one bad entry does not lose the rest"
        assert report.files_skipped == 1
        assert "no download url" in report.file_skips[0]
        assert "?attachment=a1" in report.file_skips[0], "linked, so it can be chased in ClickUp"
        assert "no-link.pdf" not in report.file_skips[0], "identifiers only (FR-30)"
