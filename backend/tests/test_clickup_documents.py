"""What on a task counts as a document, and what identity it gets."""

from __future__ import annotations

import pytest

from clickup import config, documents
from clickup.model import Task

from test_clickup_model import task_payload


@pytest.fixture(autouse=True)
def default_scope(monkeypatch):
    """No list filter, 500-character floor. Tests narrow it themselves."""
    monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset())
    monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset())
    monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 500)
    monkeypatch.setattr(config, "SUPPORTED_EXTENSIONS", frozenset({"pdf", "docx"}))
    monkeypatch.setattr(config, "MAX_ATTACHMENT_BYTES", 25 * 1024 * 1024)


def long_task(**overrides):
    overrides.setdefault("markdown_description", "x" * 600)
    return Task.parse(task_payload(**overrides))


def pdf(identifier="a1", size=1000, title="report.pdf"):
    return {"id": identifier, "title": title, "extension": "pdf",
            "size": size, "url": f"https://files/{identifier}"}


class TestEligibility:
    def test_an_unfinished_task_is_never_eligible(self):
        task = long_task(status={"status": "qa", "type": "done"})
        eligible, reason = documents.task_is_eligible(task)
        assert not eligible and "not closed" in reason

    def test_a_closed_task_with_a_long_description_is_eligible(self):
        assert documents.task_is_eligible(long_task())[0]

    def test_an_admin_bucket_with_no_content_is_not(self):
        """'Meetings & Communication' closes constantly and carries nothing."""
        task = Task.parse(
            task_payload(name="Meetings & Communication", markdown_description="")
        )
        eligible, reason = documents.task_is_eligible(task)
        assert not eligible and "description" in reason

    def test_a_short_description_still_qualifies_when_a_report_is_attached(self):
        task = Task.parse(task_payload(markdown_description="", attachments=[pdf()]))
        assert documents.task_is_eligible(task)[0]

    def test_a_blocked_list_is_excluded(self, monkeypatch):
        monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset({"901113478234"}))
        eligible, reason = documents.task_is_eligible(long_task())
        assert not eligible and "not in scope" in reason

    def test_an_allowlist_excludes_everything_outside_it(self, monkeypatch):
        monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset({"other-list"}))
        assert not documents.task_is_eligible(long_task())[0]

    def test_the_blocklist_beats_the_allowlist(self, monkeypatch):
        monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset({"901113478234"}))
        monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset({"901113478234"}))
        assert not documents.task_is_eligible(long_task())[0]


class TestIdentity:
    """The identity has to come from ClickUp's ids, never from a download URL.

    Those URLs are signed and expire in minutes, and canonical_url keeps query
    strings, so a URL-derived key would change on every fetch and index the same
    report over and over.
    """

    def test_two_attachments_on_one_task_get_different_identities(self):
        task = Task.parse(task_payload(attachments=[pdf("a1"), pdf("a2")]))
        first = documents.attachment_document(task, task.attachments[0], "x" * 300)
        second = documents.attachment_document(task, task.attachments[1], "x" * 300)
        assert first.source_path != second.source_path
        assert first.key != second.key

    def test_an_attachment_is_distinct_from_the_description(self):
        task = long_task(attachments=[pdf()])
        description = documents.description_document(task)
        attachment = documents.attachment_document(task, task.attachments[0], "x" * 300)
        assert description.source_path != attachment.source_path

    def test_the_citation_url_still_opens_the_task(self):
        task = Task.parse(task_payload(attachments=[pdf()]))
        document = documents.attachment_document(task, task.attachments[0], "x" * 300)
        assert document.source_url.startswith("https://app.clickup.com/t/868jzjurj")

    def test_identity_is_stable_across_runs(self):
        task = long_task()
        assert (
            documents.description_document(task).source_path
            == documents.description_document(task).source_path
        )

    def test_the_hash_changes_when_the_text_does(self):
        task = long_task()
        first = documents.description_document(task)
        second = documents.description_document(long_task(markdown_description="y" * 600))
        assert first.content_hash != second.content_hash

    def test_the_key_carries_words_for_keyword_search(self):
        """The key becomes source_name, which is part of the generated tsvector."""
        key = documents.description_document(long_task()).key
        assert "produce-post-campaign-report" in key
        assert "868jzjurj" in key


class TestAttachmentSelection:
    def test_unsupported_types_are_dropped(self):
        task = Task.parse(
            task_payload(attachments=[
                pdf(), {"id": "b", "title": "sheet.xlsx", "extension": "xlsx",
                        "size": 10, "url": "https://files/b"}])
        )
        assert [a.id for a in documents.eligible_attachments(task)] == ["a1"]

    def test_oversized_attachments_are_dropped(self, monkeypatch):
        monkeypatch.setattr(config, "MAX_ATTACHMENT_BYTES", 100)
        task = Task.parse(task_payload(attachments=[pdf(size=1000)]))
        assert documents.eligible_attachments(task) == []

    def test_an_attachment_with_no_url_is_dropped(self):
        task = Task.parse(
            task_payload(attachments=[{"id": "a1", "title": "r.pdf",
                                       "extension": "pdf", "size": 10}])
        )
        assert documents.eligible_attachments(task) == []


class TestContextHeader:
    """Provenance goes in the indexed text, not only in metadata: retrieval
    scores against content, and the model answering sees the chunk."""

    def test_the_header_names_the_client_project_and_task(self):
        markdown = documents.description_document(long_task()).markdown
        assert "REE Medical | Retainer" in markdown
        assert "https://app.clickup.com/t/868jzjurj" in markdown

    def test_an_attachment_header_names_the_file(self):
        task = Task.parse(task_payload(attachments=[pdf(title="Q3 Report.pdf")]))
        document = documents.attachment_document(task, task.attachments[0], "body " * 100)
        assert "Q3 Report.pdf" in document.markdown

    def test_metadata_carries_the_ids_a_later_rbac_filter_will_need(self):
        document = documents.description_document(long_task())
        assert document.metadata["clickup_task_id"] == "868jzjurj"
        assert document.metadata["clickup_list_id"] == "901113478234"


class TestSubtaskParentInTheHeader:
    """Half the indexed ClickUp documents are subtasks.

    `clickup_parent_id` sat on the inventory row, where neither retrieval nor
    the model can reach it, so a question about one feature returned sibling
    chunks with nothing saying they described parts of the same work.
    """

    def test_a_subtask_names_its_parent(self):
        task = long_task(parent="86caxqxvv")
        markdown = documents.description_document(
            task, parent_name="Feature 1.1: Authentication"
        ).markdown
        assert "Parent: Feature 1.1: Authentication" in markdown

    def test_the_parent_is_linkable(self):
        task = long_task(parent="86caxqxvv")
        markdown = documents.description_document(task, parent_name="x").markdown
        assert "https://app.clickup.com/t/86caxqxvv" in markdown

    def test_a_top_level_task_gains_no_parent_line(self):
        """Non-subtasks must be untouched, or every one of them re-embeds for a
        header change that says nothing about them."""
        markdown = documents.description_document(long_task()).markdown
        assert "Parent:" not in markdown

    def test_an_unresolvable_parent_falls_back_to_the_id(self):
        """A relationship recorded badly still beats one not recorded, and the
        name is a nicety that must never fail the document."""
        markdown = documents.description_document(
            long_task(parent="86caxqxvv"), parent_name=""
        ).markdown
        assert "Parent: 86caxqxvv" in markdown

    def test_an_attachment_document_carries_it_too(self):
        task = Task.parse(
            task_payload(parent="86caxqxvv", attachments=[pdf(title="Spec.pdf")])
        )
        document = documents.attachment_document(
            task, task.attachments[0], "body " * 100, parent_name="Feature 1.1"
        )
        assert "Parent: Feature 1.1" in document.markdown

    def test_the_resolved_name_is_recorded_beside_the_id(self):
        document = documents.description_document(
            long_task(parent="86caxqxvv"), parent_name="Feature 1.1"
        )
        assert document.metadata["clickup_parent_id"] == "86caxqxvv"
        assert document.metadata["clickup_parent_name"] == "Feature 1.1"

    def test_adding_a_parent_changes_the_hash(self):
        """This is what makes the 30 existing subtask documents re-index, and
        what would have made them silently stale if the header were changed
        without one."""
        without = documents.description_document(long_task(parent="86caxqxvv"))
        with_name = documents.description_document(
            long_task(parent="86caxqxvv"), parent_name="Feature 1.1"
        )
        assert without.content_hash != with_name.content_hash
