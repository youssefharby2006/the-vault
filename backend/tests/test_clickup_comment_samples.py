"""The comment builder against real submission threads.

Reads an extract of real ClickUp submissions, which is confidential and
therefore deliberately not in the repository. Point VAULT_SAMPLES at it to run
these; without it they skip, so CI and a fresh clone are unaffected.

    VAULT_SAMPLES=~/Downloads/ingestion-samples/samples.jsonl uv run pytest

What real data settles that invented data cannot: how much of a thread is
automated noise, how large a real thread gets, and whether the floor ever fires.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from clickup import config
from clickup.comments import comment_document
from clickup.model import Comment, Task

SAMPLES = Path(
    os.environ.get(
        "VAULT_SAMPLES",
        Path.home() / "Downloads" / "ingestion-samples" / "samples.jsonl",
    )
).expanduser()

pytestmark = pytest.mark.skipif(
    not SAMPLES.is_file(), reason=f"no submission samples at {SAMPLES}"
)


def records() -> list[dict]:
    return [json.loads(line) for line in SAMPLES.read_text().splitlines() if line.strip()]


def as_task(record: dict) -> Task:
    return Task.parse({
        "id": record["task_id"],
        "name": record["task_name"],
        "url": f"https://app.clickup.com/t/{record['task_id']}",
        "status": {"status": "Closed", "type": "closed"},
        "list": {"id": "L1", "name": record["client"]},
        "date_updated": "1787000000000",
        "markdown_description": "",
    })


def as_comments(record: dict) -> list[Comment]:
    parsed = []
    for index, entry in enumerate(record["thread"]):
        comment = Comment.parse(
            {
                "id": f"{record['task_id']}-{index}",
                "comment_text": entry["text"],
                "user": {"username": entry["author"]},
                "date": "1787000000000",
            },
            parent_comment_id="parent" if entry["depth"] else "",
        )
        if comment is not None:
            parsed.append(comment)
    return parsed


@pytest.fixture(scope="module")
def built():
    out = []
    for record in records():
        comments = as_comments(record)
        out.append((record, comments, comment_document(as_task(record), comments)))
    return out


class TestEveryThreadSurvives:
    def test_every_sample_produces_a_document(self, built):
        """A real submission thread is always worth indexing. Any that came back
        None would mean the floor or the author filter is too aggressive."""
        missing = [r["task_id"] for r, _, doc in built if doc is None]
        assert missing == [], f"no document built for {missing}"

    def test_the_floor_never_fires_on_real_threads(self, built):
        """MIN_COMMENT_CHARS exists for a task whose only comment is a bare
        link. It should not be turning away actual submissions."""
        for record, _, doc in built:
            assert len(doc.markdown) > config.MIN_COMMENT_CHARS, record["task_id"]


class TestAutomatedNoise:
    def test_bot_comments_are_dropped(self, built):
        """ClickBot posts progress nags and QA handoffs. In this sample that is
        191 of 512 comments: indexed, they match on `review`, `update` and
        `task` and push real answers out of the top results."""
        bot_in = sum(
            1
            for record, _, _ in built
            for entry in record["thread"]
            if entry["author"].lower() in config.IGNORED_COMMENT_AUTHORS
        )
        assert bot_in > 0, "the sample should contain bot comments to drop"

        kept = sum(doc.comment_count for _, _, doc in built)
        total = sum(len(comments) for _, comments, _ in built)
        assert kept == total - bot_in

    def test_no_bot_text_reaches_the_index(self, built):
        for _, _, doc in built:
            assert "DAILY PROGRESS UPDATE NEEDED" not in doc.markdown
            assert "This task is overdue" not in doc.markdown

    def test_a_thread_of_only_bot_comments_yields_nothing(self):
        task = as_task(records()[0])
        bot = [
            Comment.parse({"id": "b1", "comment_text": "🚨 @assignees → This task is overdue. " * 10,
                           "user": {"username": "ClickBot"}, "date": "1787000000000"})
        ]
        assert comment_document(task, bot) is None


class TestProvenanceAndShape:
    def test_the_client_is_named_in_every_document(self, built):
        """A comment chunk retrieved alone has to say whose project it is."""
        for record, _, doc in built:
            assert record["client"] in doc.markdown

    def test_every_document_has_its_own_identity(self, built):
        paths = [doc.source_path for _, _, doc in built]
        assert len(paths) == len(set(paths))

    def test_replies_are_marked_where_the_sample_has_them(self, built):
        with_replies = [
            (r, doc) for r, _, doc in built if any(e["depth"] for e in r["thread"])
        ]
        assert with_replies, "the sample should contain threaded replies"
        for record, doc in with_replies:
            assert "replied" in doc.markdown, record["task_id"]

    def test_authors_are_carried_into_the_text(self, built):
        for record, comments, doc in built:
            humans = {
                c.author for c in comments
                if c.author.lower() not in config.IGNORED_COMMENT_AUTHORS
            }
            for author in humans:
                assert author in doc.markdown, f"{record['task_id']}: {author}"


class TestScale:
    def test_the_corpus_is_the_size_the_design_assumed(self, built):
        """Recorded rather than asserted tightly: the point is that a thread is
        a real document, not a line or two. The largest here is 40k+ characters,
        which is why the docstring no longer claims re-chunking is free."""
        sizes = sorted(len(doc.markdown) for _, _, doc in built)
        assert sizes[len(sizes) // 2] > 1000, "median thread should be substantial"
        assert max(sizes) > 20000, "the sample should include a long thread"
