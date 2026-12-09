"""The decision that keeps the index correct, and the cursor that keeps it complete.

Modelled on test_clickup_sync.py: the expensive stages are stubbed, the source
is a fake, and what is asserted is which documents were built, which were
written, which were pruned, and where the watermark stopped.
"""

from __future__ import annotations

import contextlib
import threading

import pytest

from clickup.readers import UnreadableDocument
from ingestion_pipeline import inventory
from ingestion_pipeline.inventory import DocumentState
from ingestion_pipeline.locks import DocumentBusy
from notion import config, sync
from notion.blocks import RenderedPage
from notion.client import FileTooLarge, NotionStopped, PageGone
from notion.model import FileBlock, Page, PageDocument
from notion.sync import Outcome, SyncReport, ingest_document, sync_once

HEX = "3d3e594a4130808d941fdd026c2ffb72"
OTHER = "4e4e594a4130808d941fdd026c2ffb73"


def page(page_id=HEX, *, title="Checklist", edited=1000, status="Done", has_status=True, **overrides) -> Page:
    fields = dict(id=page_id, title=title, last_edited_ms=edited, parent_type="database_id",
                  parent_id="a" * 32, parent_title="Projects", has_status=has_status, status_name=status)
    fields.update(overrides)
    return Page(**fields)


def document(markdown="body text", path=f"https://www.notion.so/{HEX}") -> PageDocument:
    return PageDocument(key=f"notion_checklist_{HEX}_page", source_url=path, title="Checklist",
                        markdown=markdown, page_id=HEX, kind="page",
                        metadata={"notion_page_id": HEX, "notion_last_edited": 1000})


def state_for(doc: PageDocument, *, content_hash=None, metadata=None) -> DocumentState:
    return DocumentState(collection=config.COLLECTION, source_path=doc.source_path, document_key=doc.key,
                         content_hash=content_hash or doc.content_hash, chunk_count=3, title=doc.title,
                         metadata=metadata or {})


@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    """Stub the expensive stages and capture what the decision asked for."""
    calls = {"stages": [], "recorded": [], "cursor": [], "indexed": [], "deleted": []}
    from ingestion_pipeline import document as layout
    monkeypatch.setattr(layout, "LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(sync, "withdraw_page_references", lambda page: sync.ReferenceDiff())
    monkeypatch.setattr(config, "COMMENTS_ENABLED", False)
    monkeypatch.setattr(config, "FINISHED_STATUS_NAMES", frozenset({"done"}))
    monkeypatch.setattr(config, "ALLOWED_PARENT_IDS", frozenset())
    monkeypatch.setattr(config, "BLOCKED_PARENT_IDS", frozenset())
    monkeypatch.setattr(config, "RECHECK_ENABLED", False)
    monkeypatch.setattr(sync.attachments_config, "ENABLED", False)
    monkeypatch.setattr(sync, "document_lock", lambda key: contextlib.nullcontext())
    monkeypatch.setattr(sync, "_run_stages", lambda doc, **_: (calls["stages"].append(doc.key) or 5))
    monkeypatch.setattr(sync, "delete_source", lambda dsn, collection, path: calls["deleted"].append(path) or 1)
    monkeypatch.setattr(inventory, "record", lambda **kw: calls["recorded"].append(kw))
    monkeypatch.setattr(inventory, "forget", lambda *a, **k: None)
    monkeypatch.setattr(inventory, "lookup", lambda collection, path: next(
        (state for state in calls["indexed"] if state.source_path == path), None,
    ))
    monkeypatch.setattr(inventory, "documents_by_metadata", lambda *a, **k: calls["indexed"])
    monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)
    monkeypatch.setattr(inventory, "write_cursor", lambda name, position, **kw: calls["cursor"].append(position))
    monkeypatch.setattr(inventory, "least_recently_checked", lambda *a, **k: [])
    monkeypatch.setattr(inventory, "mark_checked", lambda *a, **k: None)
    return calls


class TestThreeWayDecision:
    def test_an_unseen_document_is_inserted(self, pipeline):
        outcome, chunks = ingest_document(document())
        assert outcome is Outcome.INSERTED and chunks == 5
        assert pipeline["stages"] == [f"notion_checklist_{HEX}_page"]
        assert pipeline["recorded"][0]["origin"] == "notion"
        assert pipeline["recorded"][0]["sensitivity"] == config.SENSITIVITY

    def test_an_identical_document_does_no_work(self, monkeypatch, pipeline):
        doc = document()
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: state_for(doc))
        assert ingest_document(doc) == (Outcome.UNCHANGED, 0)
        assert pipeline["stages"] == [] and pipeline["recorded"] == []

    def test_a_changed_document_is_replaced(self, monkeypatch, pipeline):
        doc = document("revised")
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: state_for(doc, content_hash="stale"))
        outcome, _ = ingest_document(doc)
        assert outcome is Outcome.REPLACED and pipeline["stages"] == [doc.key]

    def test_an_older_read_never_replaces_a_newer_write(self, monkeypatch, pipeline):
        """The stale-write guard: compared under the lock, by last_edited_time."""
        doc = document("older text")
        newer = state_for(doc, content_hash="newer", metadata={"notion_last_edited": 2000})
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: newer)
        assert ingest_document(doc) == (Outcome.UNCHANGED, 0)
        assert pipeline["stages"] == []

    def test_no_chunks_means_no_inventory_row(self, monkeypatch, pipeline):
        monkeypatch.setattr(sync, "_run_stages", lambda doc, **_: 0)
        assert ingest_document(document())[0] is Outcome.SKIPPED
        assert pipeline["recorded"] == []

    def test_a_busy_document_holds_the_cursor(self, monkeypatch, pipeline):
        def busy(key):
            raise DocumentBusy(key)

        monkeypatch.setattr(sync, "document_lock", busy)
        outcome, _ = ingest_document(document())
        assert outcome is Outcome.FAILED and not outcome.is_settled


class FakeSource:
    def __init__(self, pages, *, bodies=None, files=None, fail_render=(), gone=(), downloads=None):
        self.pages = {p.id: p for p in pages}
        self.bodies = bodies or {}
        self.files = files or {}
        self.fail_render = set(fail_render)
        self.gone = set(gone)
        self.downloads = downloads or {}
        self.rendered: list[str] = []
        self.closed = False

    def pages_edited_since(self, cursor_ms):
        return sorted((p for p in self.pages.values() if p.last_edited_ms > cursor_ms),
                       key=lambda p: (p.last_edited_ms, p.id))

    def get_page(self, page_id):
        if page_id in self.gone:
            raise PageGone(page_id)
        return self.pages[page_id]

    def parent_title(self, parent_type, parent_id):
        return "Projects"

    def render_page(self, page_id):
        self.rendered.append(page_id)
        if page_id in self.fail_render:
            raise ConnectionError("notion is down")
        return RenderedPage(markdown=self.bodies.get(page_id, ""), file_blocks=self.files.get(page_id, []))

    def get_block(self, block_id):
        return {"type": "file", "file": {"file": {"url": f"fresh://{block_id}"}}}

    def download_file(self, url, *, max_bytes=None):
        result = self.downloads.get(url, b"%PDF-1.4 bytes")
        if isinstance(result, Exception):
            raise result
        return result

    def comments_for(self, page_id):
        return []

    def user_name(self, user_id):
        return ""

    def close(self):
        self.closed = True


class TestOnePass:
    def test_a_finished_page_with_a_body_is_indexed_and_the_cursor_advances(self, pipeline):
        source = FakeSource([page(edited=1000)], bodies={HEX: "## Steps\n\n* one"})
        report = sync_once(source)
        assert report.pages_seen == 1 and report.pages_eligible == 1
        assert report.inserted == 1 and report.chunks_written == 5
        assert pipeline["cursor"] == [1000]
        assert not report.errors and not source.closed  # a caller's source is the caller's

    def test_a_blank_page_settles_with_nothing_indexed(self, pipeline):
        report = sync_once(FakeSource([page(edited=1000)], bodies={HEX: ""}))
        assert report.pages_eligible == 1 and report.inserted == 0
        assert pipeline["cursor"] == [1000] and not report.errors

    def test_a_draft_page_is_not_rendered_and_what_it_left_is_pruned(self, pipeline):
        pipeline["indexed"].append(state_for(document()))
        source = FakeSource([page(status="Draft", edited=1000)], bodies={HEX: "secret draft"})
        report = sync_once(source)
        assert source.rendered == []
        assert report.pages_eligible == 0 and report.removed == 1
        assert pipeline["deleted"] == [f"https://www.notion.so/{HEX}"]
        assert pipeline["cursor"] == [1000]

    def test_a_page_out_of_scope_is_pruned_too(self, monkeypatch, pipeline):
        monkeypatch.setattr(config, "BLOCKED_PARENT_IDS", frozenset({"a" * 32}))
        pipeline["indexed"].append(state_for(document()))
        report = sync_once(FakeSource([page(edited=1000)], bodies={HEX: "body"}))
        assert report.removed == 1 and report.inserted == 0

    def test_a_render_failure_freezes_the_cursor_below_the_page(self, pipeline):
        source = FakeSource(
            [page(HEX, edited=1000), page(OTHER, title="Other", edited=2000)],
            bodies={HEX: "one", OTHER: "two"}, fail_render={HEX},
        )
        report = sync_once(source)
        # The later page is still processed; the watermark stops before the failure.
        assert report.inserted == 1 and report.failed == 0
        assert len(report.errors) == 1 and "could not render" in report.errors[0]
        assert pipeline["cursor"] == []

    def test_a_page_gone_between_listing_and_read_is_not_an_error(self, pipeline):
        report = sync_once(FakeSource([page(edited=1000)], gone={HEX}))
        assert not report.errors and pipeline["cursor"] == [1000] and pipeline["deleted"] == []

    def test_a_removed_file_is_pruned_and_the_body_kept(self, pipeline):
        body = document()
        old_file = document(path=f"https://www.notion.so/{HEX}?file=oldblock")
        pipeline["indexed"].extend([state_for(body), state_for(old_file)])
        report = sync_once(FakeSource([page(edited=1000)], bodies={HEX: "body text"}))
        assert report.removed == 1 and pipeline["deleted"] == [old_file.source_path]

    def test_stopping_defers_the_rest_and_freezes_the_cursor(self, pipeline):
        stop = threading.Event()
        stop.set()
        report = sync_once(FakeSource([page(edited=1000)], bodies={HEX: "x"}), stop=stop)
        assert report.deferred == 1 and pipeline["cursor"] == []

    def test_the_ingest_budget_freezes_the_cursor(self, pipeline):
        source = FakeSource([page(HEX, edited=1000), page(OTHER, title="O", edited=2000)],
                            bodies={HEX: "one", OTHER: "two"})
        report = sync_once(source, max_ingests=1)
        assert report.inserted == 1 and report.deferred == 1
        assert pipeline["cursor"] == [1000]

    def test_since_never_moves_the_cursor_past_what_it_did_not_list(self, monkeypatch, pipeline):
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 500)
        report = sync_once(FakeSource([page(edited=2000)], bodies={HEX: "x"}), since=1500)
        assert report.inserted == 1 and pipeline["cursor"] == []

    def test_no_credentials_means_no_pass_and_a_reason(self, monkeypatch, pipeline):
        monkeypatch.setattr(config, "TOKEN", "")
        report = sync_once()
        assert report.errors and "NOTION_TOKEN" in report.errors[0]


class TestFiles:
    def block(self, name="report.pdf", block_id="blk1"):
        return FileBlock(block_id=block_id, name=name, url="signed://stale")

    def test_a_pdf_block_becomes_its_own_document_from_a_fresh_url(self, monkeypatch, pipeline):
        monkeypatch.setattr(sync, "to_markdown", lambda data, ext, filename=None: "Rollback window: 48 hours")
        source = FakeSource([page(edited=1000)], bodies={HEX: "body"}, files={HEX: [self.block()]})
        report = sync_once(source)
        assert report.inserted == 2
        assert pipeline["stages"] == [f"notion_checklist_{HEX}_page", f"notion_checklist_{HEX}_file-blk1"]

    def test_an_oversized_file_keeps_its_last_indexed_version(self, pipeline):
        kept = document(path=f"https://www.notion.so/{HEX}?file=blk1")
        pipeline["indexed"].append(state_for(kept))
        source = FakeSource([page(edited=1000)], bodies={HEX: "body"}, files={HEX: [self.block()]},
                            downloads={"fresh://blk1": FileTooLarge("over")})
        report = sync_once(source)
        assert report.files_skipped == 1 and report.removed == 0 and not report.errors
        assert pipeline["cursor"] == [1000]

    def test_an_unreadable_file_is_a_verdict_not_a_failure(self, monkeypatch, pipeline):
        def unreadable(data, ext, filename=None):
            raise UnreadableDocument("no text layer")

        monkeypatch.setattr(sync, "to_markdown", unreadable)
        source = FakeSource([page(edited=1000)], bodies={HEX: "body"}, files={HEX: [self.block()]})
        report = sync_once(source)
        assert report.files_skipped == 1 and not report.errors and pipeline["cursor"] == [1000]
        assert "report.pdf" not in report.file_skips[0]  # FR-30: ids, not names

    def test_a_download_outage_freezes_the_cursor_and_prunes_nothing(self, pipeline):
        pipeline["indexed"].append(state_for(document(path=f"https://www.notion.so/{HEX}?file=other")))
        source = FakeSource([page(edited=1000)], bodies={HEX: "body"}, files={HEX: [self.block()]},
                            downloads={"fresh://blk1": ConnectionError("s3 down")})
        report = sync_once(source)
        assert report.errors and report.removed == 0 and pipeline["cursor"] == []

    def test_a_shutdown_mid_download_is_not_an_error(self, pipeline):
        source = FakeSource([page(edited=1000)], bodies={HEX: "body"}, files={HEX: [self.block()]},
                            downloads={"fresh://blk1": NotionStopped("stop")})
        report = sync_once(source)
        assert not report.errors and pipeline["cursor"] == []


class TestReport:
    def test_the_summary_reads_like_clickups(self):
        report = SyncReport(pages_seen=3, pages_eligible=2, inserted=1, unchanged=1, chunks_written=4)
        report.file_skipped("x")
        assert report.summary() == (
            "2/3 page(s) in scope: 1 new, 0 replaced, 1 unchanged, 0 skipped, 0 failed, "
            "0 removed (4 chunk(s)); files skipped: 1"
        )
