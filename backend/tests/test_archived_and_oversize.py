"""Two ways the index kept the wrong thing, found in an edge-case sweep.

An archived task is withdrawn work, but nothing read ClickUp's `archived` flag,
so it stayed searchable, citable and openable indefinitely. And an upload over
the byte ceiling was left out of what the task still carries, so a new version
over 25 MB deleted the last indexed version instead of keeping it.

Nothing here touches ClickUp, a database or Ollama.
"""

from __future__ import annotations

from types import SimpleNamespace

from clickup import config, sync
from clickup.documents import attachment_source_url, task_is_eligible
from clickup.model import Task
from clickup.sync import SyncReport
from test_clickup_model import task_payload


class TestArchived:
    def test_an_archived_task_is_not_finished_whatever_its_status(self):
        assert Task.parse(task_payload()).is_finished
        assert not Task.parse(task_payload(archived=True)).is_finished

    def test_only_a_real_true_counts(self):
        """Defensive about shape drift: a string or null is not archived."""
        assert Task.parse(task_payload(archived="true")).archived is False
        assert Task.parse(task_payload(archived=None)).archived is False

    def test_eligibility_says_why(self):
        assert task_is_eligible(Task.parse(task_payload(archived=True))) == (False, "archived")

    def test_its_comment_thread_is_pruned(self, monkeypatch):
        monkeypatch.setattr(config, "COMMENTS_ENABLED", True)
        monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset())
        monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset())
        pruned = []
        monkeypatch.setattr(sync, "_prune_comments", lambda task, report: pruned.append(task.id) or True)

        task = Task.parse(task_payload(archived=True))
        assert sync.ingest_comments(task, None, SyncReport(), comments=[])
        assert pruned == [task.id]


class TestAnUploadOverTheCeiling:
    def test_its_last_indexed_version_is_kept(self, monkeypatch):
        monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset())
        monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset())
        monkeypatch.setattr(config, "SUPPORTED_EXTENSIONS", frozenset({"pdf"}))
        monkeypatch.setattr(config, "MAX_ATTACHMENT_BYTES", 1_000)
        monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 10_000)
        monkeypatch.setattr(config, "INGEST_GOOGLE_FILES", False)
        monkeypatch.setattr(sync, "parent_name_for", lambda *a, **k: "")

        task = Task.parse(task_payload(attachments=[{
            "id": "a1", "title": "report-v2.pdf", "extension": "pdf",
            "mimetype": "application/pdf", "size": 5_000_000,
            "url": "https://files.example/report-v2.pdf",
        }]))
        downloads = []
        client = SimpleNamespace(download_attachment=lambda task_id, attachment_id: downloads.append(attachment_id))

        found = sync.documents_for(task, client, SyncReport())

        assert downloads == [], "over the ceiling, it is not downloaded"
        assert attachment_source_url(task, task.attachments[0]) in found.retained
