"""Task discussions: what becomes a document, and what it is called."""

from __future__ import annotations

import pytest

from clickup import config
from clickup.comments import comment_document
from clickup.model import Comment, Task

from test_clickup_model import task_payload


@pytest.fixture(autouse=True)
def defaults(monkeypatch):
    monkeypatch.setattr(config, "MIN_COMMENT_CHARS", 120)


def comment(text, author="Tanya", at=1787230000000, **kw):
    return Comment.parse({"id": kw.pop("id", "c1"), "comment_text": text,
                          "user": {"username": author}, "date": str(at), **kw})


def task(**kw):
    return Task.parse(task_payload(**kw))


LONG = ("The client confirmed on the call that the gating requirement is being "
        "withdrawn, so the download link should point at the file directly again. "
        "They asked us to leave the form unpublished rather than delete it.")


class TestCommentParsing:
    def test_comment_text_is_preferred(self):
        c = Comment.parse({"id": "c1", "comment_text": "plain", "comment": [{"text": "rich"}]})
        assert c.text == "plain"

    def test_rich_blocks_are_the_fallback(self):
        c = Comment.parse({"id": "c1", "comment": [{"text": "from "}, {"text": "blocks"}]})
        assert c.text == "from blocks"

    def test_an_empty_comment_is_dropped(self):
        assert Comment.parse({"id": "c1", "comment_text": "   "}) is None

    def test_a_comment_without_an_id_is_dropped(self):
        assert Comment.parse({"comment_text": "orphan"}) is None

    def test_the_author_falls_back_to_email_then_unknown(self):
        assert Comment.parse({"id": "c", "comment_text": "x", "user": {"email": "a@b.c"}}).author == "a@b.c"
        assert Comment.parse({"id": "c", "comment_text": "x"}).author == "unknown"

    def test_a_reply_knows_it_is_one(self):
        c = Comment.parse({"id": "r1", "comment_text": "agreed"}, parent_comment_id="c1")
        assert c.is_reply and c.parent_comment_id == "c1"


class TestDocumentBuilding:
    def test_a_substantial_thread_becomes_a_document(self):
        doc = comment_document(task(), [comment(LONG)])
        assert doc is not None
        assert doc.comment_count == 1

    def test_a_thread_below_the_floor_is_refused(self):
        """A bare 'done' or a lone link is not a discussion, and indexing it
        costs a retrievable row that answers nothing."""
        assert comment_document(task(), [comment("done")]) is None

    def test_a_task_with_no_comments_is_refused(self):
        assert comment_document(task(), []) is None

    def test_comments_with_no_text_are_refused(self):
        assert comment_document(task(), [comment("   ")] ) is None

    def test_the_identity_is_distinct_from_the_description(self):
        """Three documents can hang off one task and each must replace only
        itself."""
        doc = comment_document(task(), [comment(LONG)])
        assert doc.source_path == "https://app.clickup.com/t/868jzjurj?comments=1"
        assert doc.source_path != task().url

    def test_the_citation_still_opens_the_task(self):
        doc = comment_document(task(), [comment(LONG)])
        assert doc.source_url.startswith("https://app.clickup.com/t/868jzjurj")

    def test_the_author_and_date_are_in_the_text(self):
        """Retrieval scores against content, and who said it is most of what
        makes a comment worth having."""
        doc = comment_document(task(), [comment(LONG, author="Nicole")])
        assert "Nicole" in doc.markdown
        assert "2026-" in doc.markdown

    def test_a_reply_is_marked_as_one(self):
        thread = [
            comment(LONG, id="c1"),
            comment("Confirmed with the client, no further action needed here.",
                    id="r1", author="Omar"),
        ]
        object.__setattr__(thread[1], "is_reply", True)
        doc = comment_document(task(), thread)
        assert "replied" in doc.markdown

    def test_the_header_names_the_project(self):
        doc = comment_document(task(), [comment(LONG)])
        assert "REE Medical | Retainer" in doc.markdown
        assert "Discussion on:" in doc.markdown

    def test_a_subtask_names_its_parent(self):
        doc = comment_document(
            task(parent="868parent"), [comment(LONG)], parent_name="Parent build"
        )
        assert "Parent build" in doc.markdown

    def test_the_hash_moves_when_a_comment_is_added(self):
        one = comment_document(task(), [comment(LONG, id="c1")])
        two = comment_document(
            task(), [comment(LONG, id="c1"), comment("And a second remark that adds detail.", id="c2")]
        )
        assert one.content_hash != two.content_hash

    def test_the_hash_is_stable_for_the_same_thread(self):
        thread = [comment(LONG)]
        assert (
            comment_document(task(), thread).content_hash
            == comment_document(task(), thread).content_hash
        )

    def test_metadata_carries_the_task_id(self):
        doc = comment_document(task(), [comment(LONG)])
        assert doc.metadata["clickup_task_id"] == "868jzjurj"
        assert doc.metadata["document_kind"] == "task-comments"
