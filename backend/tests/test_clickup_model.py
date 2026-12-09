"""Parsing ClickUp payloads, including the shapes that would silently mislead."""

from __future__ import annotations

from clickup.model import Attachment, Task, slugify


def task_payload(**overrides):
    payload = {
        "id": "868jzjurj",
        "name": "Produce Post-Campaign Report",
        "url": "https://app.clickup.com/t/868jzjurj",
        "status": {"status": "Closed", "type": "closed"},
        "list": {"id": "901113478234", "name": "REE Medical | Retainer"},
        "folder": {"id": "90117590192", "name": "RFA"},
        "space": {"id": "90114062597"},
        "date_updated": "1787241056606",
        "date_closed": "1787241056606",
        "markdown_description": "## Objective\n\nProduce the report.",
        "attachments": [],
    }
    payload.update(overrides)
    return payload


class TestFinishedDetection:
    """The distinction that decides what enters the corpus.

    A real workspace had `qa`, `client qa` and `cancelled` all carrying status
    type `done`. Treating type `done` as finished would index work that is still
    in review, and work that was explicitly abandoned.
    """

    def test_closed_type_is_finished(self):
        task = Task.parse(task_payload())
        assert task.is_finished

    def test_qa_is_not_finished_despite_done_type(self):
        task = Task.parse(
            task_payload(status={"status": "qa", "type": "done"})
        )
        assert not task.is_finished

    def test_client_qa_is_not_finished(self):
        task = Task.parse(
            task_payload(status={"status": "client qa", "type": "done"})
        )
        assert not task.is_finished

    def test_cancelled_is_not_finished(self):
        task = Task.parse(
            task_payload(status={"status": "cancelled", "type": "done"})
        )
        assert not task.is_finished

    def test_in_progress_is_not_finished(self):
        task = Task.parse(
            task_payload(status={"status": "in progress", "type": "custom"})
        )
        assert not task.is_finished


class TestDefensiveParsing:
    def test_status_as_bare_string_does_not_crash(self):
        task = Task.parse(task_payload(status="Closed"))
        assert task is not None
        assert task.status == "Closed"
        # No type means it cannot be proven finished, which is the safe answer.
        assert not task.is_finished

    def test_missing_id_is_rejected(self):
        assert Task.parse({"name": "no id"}) is None

    def test_unknown_fields_are_ignored(self):
        task = Task.parse(task_payload(some_new_clickup_field={"a": 1}))
        assert task is not None
        assert task.name == "Produce Post-Campaign Report"

    def test_missing_containers_do_not_crash(self):
        task = Task.parse(
            {"id": "abc", "status": {"status": "Closed", "type": "closed"}}
        )
        assert task is not None
        assert task.list_id == ""
        assert task.url == "https://app.clickup.com/t/abc"

    def test_string_dates_become_integers(self):
        task = Task.parse(task_payload(date_updated="1787241056606"))
        assert task.date_updated == 1787241056606

    def test_unparseable_date_becomes_zero_not_an_error(self):
        task = Task.parse(task_payload(date_updated="not-a-number"))
        assert task.date_updated == 0

    def test_description_falls_back_to_text_content(self):
        payload = task_payload()
        del payload["markdown_description"]
        payload["text_content"] = "flattened text"
        assert Task.parse(payload).description == "flattened text"

    def test_subtask_is_detected_from_parent(self):
        task = Task.parse(task_payload(parent="868parent"))
        assert task.is_subtask
        assert task.parent_id == "868parent"

    def test_top_level_task_is_not_a_subtask(self):
        assert not Task.parse(task_payload()).is_subtask


class TestAttachmentParsing:
    def test_extension_is_lowercased_and_dot_stripped(self):
        attachment = Attachment.parse(
            {"id": "a1", "title": "Report.PDF", "extension": ".PDF"}
        )
        assert attachment.extension == "pdf"

    def test_extension_falls_back_to_the_filename(self):
        attachment = Attachment.parse({"id": "a1", "title": "report.docx"})
        assert attachment.extension == "docx"

    def test_missing_id_is_rejected(self):
        assert Attachment.parse({"title": "orphan.pdf"}) is None

    def test_size_defaults_to_zero_rather_than_raising(self):
        attachment = Attachment.parse({"id": "a1", "title": "x.pdf", "size": None})
        assert attachment.size == 0

    def test_attachments_are_carried_onto_the_task(self):
        task = Task.parse(
            task_payload(
                attachments=[
                    {"id": "a1", "title": "report.pdf", "url": "https://x/a1"},
                    "not-a-dict",
                    {"title": "no id"},
                ]
            )
        )
        # The malformed entries are dropped; the good one survives.
        assert [a.id for a in task.attachments] == ["a1"]


class TestSlugify:
    def test_words_survive_for_keyword_search(self):
        assert slugify("Produce Post-Campaign Report") == "produce-post-campaign-report"

    def test_punctuation_collapses(self):
        assert slugify("REQ-020\tNew Customer / Welcome") == "req-020-new-customer-welcome"

    def test_empty_input_still_yields_a_name(self):
        assert slugify("///") == "task"

    def test_length_is_bounded(self):
        assert len(slugify("word " * 100)) <= 60
