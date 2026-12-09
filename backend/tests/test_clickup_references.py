"""What a task links to, as references, and the live refresh."""

from __future__ import annotations

import httpx
import pytest

from attachments import store as reference_store
from attachments.model import TaskNotFound, TaskOutOfScope
from clickup import config
from clickup import references as refs
from clickup.model import Comment, Task

from test_clickup_model import task_payload

UUID = "3c0bb85f-7bac-4f75-8276-6a44bfa45c29"
SHEET = "https://docs.google.com/spreadsheets/d/abc123/edit#gid=0"
LOOM = "https://www.loom.com/share/xyz"


def comment(text, cid="c1"):
    return Comment.parse({"id": cid, "comment_text": text, "user": {"username": "T"}, "date": "1"})


def task_with(**overrides):
    payload = task_payload(id="t1", url="https://app.clickup.com/t/t1", **overrides)
    return Task.parse(payload)


class TestAClickUpDoc:
    def test_a_linked_doc_is_a_reference_and_a_task_link_is_not(self):
        """A Doc shares its host with task links, and was dropped with them."""
        task = task_with(markdown_description=(
            "Source: Sprint 1 (https://app.clickup.com/9015/docs/2kyr8cca-1795/2kyr8cca-1295), "
            "follows https://app.clickup.com/t/86cax8vty"
        ))
        [found] = refs.references_for(task, None)
        assert found.provider == "clickup_doc" and found.readable
        assert found.url == "https://app.clickup.com/9015/docs/2kyr8cca-1795"
        assert found.found_in == "description" and found.task_id == "t1"


class TestWhereAnUploadGoes:
    """Ruled 2026-09-08. Three destinations, decided by one question each.

    Indexed when the poll reads it into the corpus: PDF, Word in any Open XML
    extension, TXT. Referenced when `/attachment` could open it on demand:
    spreadsheets, CSV, Markdown, code, HTML. Neither when nothing can read it
    at all: a row that refuses every time it is asked is noise in a table whose
    purpose is opening files, and the poll report counts it instead.
    """

    def upload(self, name: str, extension: str):
        return task_with(attachments=[{
            "id": f"{UUID}.{extension}", "title": name, "extension": extension, "size": 10,
            "url": f"https://t1.p.clickup-attachments.com/t1/{UUID}/{name}?sig=1",
        }])

    @pytest.mark.parametrize("extension", ["pdf", "docx", "docm", "dotx", "dotm", "txt", "md"])
    def test_an_indexed_type_is_not_referenced(self, extension):
        task = self.upload(f"report.{extension}", extension)
        assert refs.references_for(task, None) == []

    @pytest.mark.parametrize("extension", ["xlsx", "csv", "json", "py", "html", "pptx", "eml", "rtf"])
    def test_a_type_the_opener_can_read_is_referenced(self, extension):
        task = self.upload(f"file.{extension}", extension)
        [found] = refs.references_for(task, None)
        assert found.provider == "clickup" and found.found_in == "attachments"
        assert found.extension == extension and found.readable

    @pytest.mark.parametrize("extension", ["doc", "odt", "png", "jpg", "webm", "drawio"])
    def test_a_type_nothing_can_read_is_not_referenced(self, extension):
        task = self.upload(f"file.{extension}", extension)
        assert refs.references_for(task, None) == [], "a row that always refuses is noise"

    def test_an_upload_with_no_download_link_is_addressed_by_task_and_id(self):
        from clickup.documents import attachment_source_url

        task = task_with(attachments=[
            {"id": f"{UUID}.xlsx", "title": "tracker.xlsx", "extension": "xlsx", "size": 10}
        ])
        [found] = refs.references_for(task, None)
        assert found.url == f"https://app.clickup.com/t/t1?attachment={UUID}.xlsx"
        assert found.url == attachment_source_url(task, task.attachments[0])
        assert found.is_clickup_file and found.found_in == "attachments"
        assert found.reference_id == f"{UUID}.xlsx"

    def test_an_unreadable_link_is_still_recorded(self):
        """A Loom cannot be read either, and is kept: the reference is the only
        record that the recording exists (ADR-003). An upload needs no such
        record, because it is on the task in ClickUp where anyone can see it."""
        task = task_with(markdown_description=f"walkthrough {LOOM}")
        [found] = refs.references_for(task, None)
        assert found.provider == "loom" and not found.readable

    def test_the_destinations_never_overlap(self):
        """`documents` downloads exactly what `references` leaves alone."""
        from clickup.documents import eligible_attachments

        extensions = ["pdf", "docx", "docm", "dotx", "dotm", "txt", "xlsx", "csv", "rtf", "png", "doc"]
        task = task_with(attachments=[
            {"id": f"{UUID}{n}.{e}", "title": f"f{n}.{e}", "extension": e, "size": 10,
             "url": f"https://t1.p.clickup-attachments.com/t1/{UUID}{n}/f{n}.{e}?sig=1"}
            for n, e in enumerate(extensions)
        ])

        indexed = {a.extension for a in eligible_attachments(task)}
        referenced = {r.extension for r in refs.references_for(task, None)}

        assert indexed == {"pdf", "docx", "docm", "dotx", "dotm", "txt"}
        assert referenced == {"xlsx", "csv", "rtf"}
        assert not indexed & referenced, "never both"
        assert set(extensions) - indexed - referenced == {"png", "doc"}, "and these are counted"


class TestReferencesFor:
    def test_attachments_description_and_comments_are_all_read(self):
        task = task_with(
            markdown_description=f"Plan is in {SHEET} for review.",
            attachments=[{
                "id": f"{UUID}.xlsx", "title": "data.xlsx", "extension": "xlsx",
                "mimetype": "application/x", "size": 10,
                "url": f"https://t1.p.clickup-attachments.com/t1/{UUID}/data.xlsx?sig=1",
            }],
        )
        found = refs.references_for(task, [comment(f"walkthrough {LOOM}")])

        by_provider = {item.provider: item for item in found}
        assert set(by_provider) == {"clickup", "google_sheets", "loom"}

        upload = by_provider["clickup"]
        assert upload.found_in == "attachments", "an xlsx is not indexed, so it is referenced"
        assert upload.is_task_attachment and upload.readable

        sheet = by_provider["google_sheets"]
        assert sheet.found_in == "description"
        assert sheet.url == "https://docs.google.com/spreadsheets/d/abc123"
        assert sheet.reference_id.startswith("link:")

        loom = by_provider["loom"]
        assert loom.found_in == "comment" and loom.comment_id == "c1"
        assert not loom.readable

    def test_indexed_uploads_are_left_to_the_poll_wherever_they_are_mentioned(self):
        """A PDF, Word file or TXT is ingested by the poll, so a question finds
        it in the corpus; recording it here too would open it a second time for
        nothing. That holds for the listed upload, for a link to it in a
        comment, and for a pasted ClickUp-hosted file the task does not list."""
        task = task_with(attachments=[{
            "id": f"{UUID}.pdf", "title": "r.pdf", "extension": "pdf", "size": 1,
            "url": f"https://t1.p.clickup-attachments.com/t1/{UUID}/r.pdf",
        }])
        found = refs.references_for(task, [
            comment(f"uploaded https://t1.p.clickup-attachments.com/t1/{UUID}/r.pdf?x=1"),
            comment("deck https://t1.p.clickup-attachments.com/t1/0d9c2b3a-1111-2222-3333-444455556666/deck%20v2.pptx", cid="c2"),
        ])
        assert found == []

    def test_a_link_to_another_clickup_task_is_navigation_not_a_document(self):
        [*found] = refs.references_for(task_with(markdown_description="see https://app.clickup.com/t/868j1zcc7"), None)
        assert found == []

    def test_a_link_in_both_places_is_recorded_where_it_was_seen_first(self):
        task = task_with(markdown_description=SHEET)
        [found] = refs.references_for(task, [comment(SHEET)])
        assert found.found_in == "description"

    def test_a_drive_linked_attachment_is_a_google_reference_with_clickups_id(self):
        task = task_with(attachments=[{
            "id": "att-2", "title": "Budget", "extension": "",
            "url": "https://docs.google.com/spreadsheets/d/zzz/edit",
        }])
        [found] = refs.references_for(task, None)
        assert found.provider == "google_sheets" and found.reference_id == "att-2"
        assert found.url == "https://docs.google.com/spreadsheets/d/zzz"

    def test_two_published_sheets_are_two_references(self):
        """Published links all normalised to `/d/e`: one of the two was lost
        and the other pointed at an export that does not exist."""
        one = "https://docs.google.com/spreadsheets/d/e/2PACX-1vTaaa/pubhtml"
        two = "https://docs.google.com/spreadsheets/d/e/2PACX-1vTbbb/pubhtml"
        found = refs.references_for(task_with(markdown_description=f"Q3: {one}\nQ4: {two}"), None)
        assert [item.url for item in found] == [one, two]
        assert len({item.reference_id for item in found}) == 2
        assert {item.provider for item in found} == {"web"}

    def test_no_comments_means_no_comment_links_not_an_error(self):
        task = task_with(markdown_description=SHEET)
        assert len(refs.references_for(task, None)) == 1


class FakeClient:
    def __init__(self, task=None, status=None, comments=None, comment_error=None):
        self._task = task
        self._status = status
        self._comments = comments or []
        self._comment_error = comment_error

    def get_task(self, task_id):
        if self._status is not None:
            request = httpx.Request("GET", f"https://api/task/{task_id}")
            response = httpx.Response(self._status, request=request)
            raise httpx.HTTPStatusError("nope", request=request, response=response)
        return self._task

    def comments_for(self, task_id):
        if self._comment_error:
            raise self._comment_error
        return self._comments


class TestRefresh:
    @pytest.fixture(autouse=True)
    def scope(self, monkeypatch):
        monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset())
        monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset())

    def test_a_task_clickup_cannot_show_is_not_found(self):
        for status in (403, 404):
            with pytest.raises(TaskNotFound):
                refs.refresh_task("t1", FakeClient(status=status))

    def test_an_outage_propagates_rather_than_reading_as_not_found(self):
        with pytest.raises(httpx.HTTPStatusError):
            refs.refresh_task("t1", FakeClient(status=503))

    def test_a_refused_token_is_not_a_missing_task(self):
        """A 401 is about the credential. Reporting it as "not a task" would
        send the person checking a link that is fine."""
        with pytest.raises(httpx.HTTPStatusError):
            refs.refresh_task("t1", FakeClient(status=401))

    def test_a_task_outside_the_allowlist_is_out_of_scope(self, monkeypatch):
        monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset({"other"}))
        with pytest.raises(TaskOutOfScope):
            refs.refresh_task("t1", FakeClient(task=task_with()))

    def test_a_refresh_syncs_what_it_found(self, monkeypatch):
        synced = []
        monkeypatch.setattr(
            reference_store, "sync_task",
            lambda facts, references, *, comments_seen: synced.append((facts, references, comments_seen)) or None,
        )
        task = task_with(markdown_description=SHEET)
        facts = refs.refresh_task("t1", FakeClient(task=task, comments=[comment(LOOM)]))

        assert facts.task_id == "t1" and facts.task_url == task.url
        [(_, references, comments_seen)] = synced
        assert {item.provider for item in references} == {"google_sheets", "loom"}
        assert comments_seen is True

    def test_unreadable_comments_do_not_fail_the_refresh_but_are_marked_unseen(self, monkeypatch):
        synced = []
        monkeypatch.setattr(
            reference_store, "sync_task",
            lambda facts, references, *, comments_seen: synced.append(comments_seen) or None,
        )
        refs.refresh_task("t1", FakeClient(task=task_with(), comment_error=RuntimeError("down")))
        assert synced == [False]
