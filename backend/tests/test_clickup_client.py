"""The REST client, and the three details that are easy to get quietly wrong."""

from __future__ import annotations

import time

import httpx
import pytest

from clickup.client import (
    AttachmentGone,
    AttachmentTooLarge,
    ClickUpClient,
    ClickUpError,
    _Pacer,
)
from clickup.model import Task
from ingestion_pipeline import retry as retry_module


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """Retries and pacing are behaviour, not something to sit through."""
    monkeypatch.setattr(retry_module.time, "sleep", lambda _: None)
    monkeypatch.setattr("clickup.client.time.sleep", lambda _: None)
    monkeypatch.setattr(_Pacer, "wait", lambda self, stop=None: None)


def build(handler, **kwargs) -> ClickUpClient:
    transport = httpx.MockTransport(handler)
    http = httpx.Client(
        transport=transport,
        headers={"Authorization": "pk_test_token", "Accept": "application/json"},
    )
    return ClickUpClient(
        token="pk_test_token", team_id="team1", client=http, **kwargs
    )


def task_json(identifier="t1", updated=200, status="Closed", status_type="closed",
              attachments=None):
    return {
        "id": identifier,
        "name": f"Task {identifier}",
        "url": f"https://app.clickup.com/t/{identifier}",
        "status": {"status": status, "type": status_type},
        "list": {"id": "L1", "name": "Client | Project"},
        "date_updated": str(updated),
        "markdown_description": "x" * 600,
        "attachments": attachments or [],
    }


class TestTaskListing:
    def test_the_token_is_sent_raw_without_a_bearer_prefix(self):
        seen = {}

        def handler(request):
            seen["auth"] = request.headers.get("authorization")
            return httpx.Response(200, json={"tasks": []})

        build(handler).finished_tasks_since(0)
        assert seen["auth"] == "pk_test_token"

    def test_closed_tasks_are_requested_explicitly(self):
        """They are excluded by default, and the result is an empty array with
        no error, which reads exactly like 'nothing has closed'."""
        seen = {}

        def handler(request):
            seen["params"] = dict(request.url.params)
            return httpx.Response(200, json={"tasks": []})

        build(handler).finished_tasks_since(0)
        assert seen["params"]["include_closed"] == "true"
        assert seen["params"]["date_updated_gt"] == "0"

    def test_only_finished_tasks_come_back(self):
        """qa and cancelled carry status type `done` in a real workspace."""
        def handler(request):
            return httpx.Response(200, json={"tasks": [
                task_json("closed1", status="Closed", status_type="closed"),
                task_json("inqa", status="qa", status_type="done"),
                task_json("cancelled", status="cancelled", status_type="done"),
                task_json("wip", status="in progress", status_type="custom"),
            ]})

        tasks = build(handler).finished_tasks_since(0)
        assert [t.id for t in tasks] == ["closed1"]

    def test_results_are_oldest_first_so_the_watermark_is_safe(self):
        def handler(request):
            return httpx.Response(200, json={"tasks": [
                task_json("c", updated=300), task_json("a", updated=100),
                task_json("b", updated=200),
            ]})

        tasks = build(handler).finished_tasks_since(0)
        assert [t.date_updated for t in tasks] == [100, 200, 300]

    def test_pagination_continues_until_a_short_page(self):
        pages = []

        def handler(request):
            page = int(request.url.params["page"])
            pages.append(page)
            if page == 0:
                return httpx.Response(200, json={
                    "tasks": [task_json(f"t{i}", updated=i + 1) for i in range(100)]
                })
            return httpx.Response(200, json={"tasks": [task_json("last", updated=999)]})

        tasks = build(handler).finished_tasks_since(0)
        assert pages == [0, 1]
        assert len(tasks) == 101

    def test_duplicates_across_pages_are_collapsed(self):
        def handler(request):
            page = int(request.url.params["page"])
            if page == 0:
                return httpx.Response(200, json={
                    "tasks": [task_json("dup", updated=1)] * 100
                })
            return httpx.Response(200, json={"tasks": []})

        assert len(build(handler).finished_tasks_since(0)) == 1

    def test_the_per_poll_cap_is_honoured(self):
        def handler(request):
            return httpx.Response(200, json={
                "tasks": [task_json(f"t{i}", updated=i + 1) for i in range(50)]
            })

        assert len(build(handler).finished_tasks_since(0, limit=10)) == 10

    def test_a_missing_tasks_array_is_an_error_not_an_empty_poll(self):
        """Silently reading a broken payload as 'nothing closed' would stall the
        sync indefinitely with no signal."""
        def handler(request):
            return httpx.Response(200, json={"err": "Team not authorized"})

        with pytest.raises(ClickUpError, match="no 'tasks' array"):
            build(handler).finished_tasks_since(0)

    def test_non_json_is_an_error(self):
        def handler(request):
            return httpx.Response(200, text="<html>maintenance</html>")

        with pytest.raises(ClickUpError, match="non-JSON"):
            build(handler).finished_tasks_since(0)


class TestRateLimiting:
    def test_a_429_is_retried_and_eventually_succeeds(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "1"}, json={})
            return httpx.Response(200, json={"tasks": []})

        build(handler).finished_tasks_since(0)
        assert calls["n"] == 2

    def test_a_400_is_not_retried(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(400, json={"err": "bad request"})

        with pytest.raises(httpx.HTTPStatusError):
            build(handler).finished_tasks_since(0)
        assert calls["n"] == 1

    def test_pacing_spaces_requests_out(self, monkeypatch):
        monkeypatch.undo()
        pacer = _Pacer(per_minute=60)
        slept = []
        monkeypatch.setattr("clickup.client.time.sleep", lambda d: slept.append(d))
        pacer.wait()
        pacer.wait()
        assert slept and slept[-1] > 0


class TestAttachmentDownload:
    """The download URL is signed, expires in minutes, and is single-use on
    workspaces with private attachments enabled. Retrying one is guaranteed to
    fail, so every attempt has to re-read the task for a new one."""

    def test_a_retry_uses_a_freshly_issued_url(self):
        issued = []
        attempts = {"n": 0}

        def handler(request):
            if "/task/" in str(request.url):
                issued.append(f"https://files/blob?sig=token{len(issued)}")
                return httpx.Response(200, json=task_json(
                    "t1", attachments=[{"id": "a1", "title": "r.pdf",
                                        "extension": "pdf", "size": 10,
                                        "url": issued[-1]}]))

            attempts["n"] += 1
            if attempts["n"] == 1:
                return httpx.Response(503)
            return httpx.Response(200, content=b"%PDF-1.7 payload")

        data = build(handler).download_attachment("t1", "a1")

        assert data == b"%PDF-1.7 payload"
        # Two distinct signatures issued: the retry did not reuse the spent one.
        assert len(issued) == 2 and issued[0] != issued[1]

    def test_a_missing_attachment_is_permanent_not_retried(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(200, json=task_json("t1", attachments=[]))

        with pytest.raises(AttachmentGone):
            build(handler).download_attachment("t1", "gone")
        assert calls["n"] == 1

    def test_a_download_over_the_cap_is_aborted_mid_stream(self):
        """The size in the metadata is what ClickUp claims, not what it sends."""
        def handler(request):
            if "/task/" in str(request.url):
                return httpx.Response(200, json=task_json(
                    "t1", attachments=[{"id": "a1", "title": "r.pdf",
                                        "extension": "pdf", "size": 1,
                                        "url": "https://files/blob"}]))
            return httpx.Response(200, content=b"x" * 5000)

        with pytest.raises(ClickUpError, match="exceeded"):
            build(handler).download_attachment("t1", "a1", max_bytes=100)

    def test_an_attachment_with_no_url_is_an_error(self):
        def handler(request):
            return httpx.Response(200, json=task_json(
                "t1", attachments=[{"id": "a1", "title": "r.pdf",
                                    "extension": "pdf", "size": 10}]))

        with pytest.raises(ClickUpError, match="no url"):
            build(handler).download_attachment("t1", "a1")


class TestGetTask:
    def test_asks_for_the_markdown_description(self):
        """A link pasted as a bookmark card lives only in the markdown, and so
        do the headings a description is indexed under (seen live 2026-09-07)."""
        seen = {}

        def handler(request):
            seen["params"] = dict(request.url.params)
            return httpx.Response(200, json=task_json("t1"))

        build(handler).get_task("t1")
        assert seen["params"]["include_markdown_description"] == "true"


class TestUnfinishedTasksInTheListing:
    def test_dropped_by_default_and_kept_when_the_caller_says_so(self):
        """A reopened task is only worth fetching when the index holds its
        documents; the listing lets the caller make that call."""
        def handler(request):
            return httpx.Response(200, json={"tasks": [
                task_json("open1", 300, status="on hold", status_type="custom"),
                task_json("done1", 400),
            ]})

        assert [t.id for t in build(handler).finished_tasks_since(0)] == ["done1"]
        kept = build(handler).finished_tasks_since(0, keep=lambda task: task.id == "open1")
        assert [t.id for t in kept] == ["open1", "done1"]


class TestTheListingHasNoPageCount:
    """Counts per poll are unbounded by ruling. A 100-page count ended a
    `--full` backfill at 10,000 listed tasks of every status and said nothing."""

    def test_more_than_a_hundred_full_pages_are_all_read(self):
        pages = []

        def handler(request):
            page = int(request.url.params["page"])
            pages.append(page)
            size = 100 if page <= 100 else 1
            return httpx.Response(200, json={"tasks": [
                task_json(f"p{page}t{i}", updated=page * 100 + i + 1) for i in range(size)
            ]})

        tasks = build(handler).finished_tasks_since(0)
        assert pages == list(range(102))
        assert len(tasks) == 10_101

    def test_a_full_page_with_nothing_new_is_an_error_not_a_stop(self):
        """The API ignoring the page number. Stopping would hand back a partial
        listing for the cursor to pass; an error leaves the cursor alone."""
        pages = []

        def handler(request):
            pages.append(int(request.url.params["page"]))
            return httpx.Response(200, json={"tasks": [
                task_json(f"t{i}", updated=i + 1) for i in range(100)
            ]})

        with pytest.raises(ClickUpError, match="did not advance"):
            build(handler).finished_tasks_since(0)
        assert pages == [0, 1]

    def test_a_page_of_tasks_the_parser_refuses_is_still_progress(self, monkeypatch):
        parse = Task.parse
        monkeypatch.setattr(Task, "parse", classmethod(
            lambda cls, raw: None if str(raw.get("id")).startswith("bad") else parse(raw)
        ))
        pages = []

        def handler(request):
            page = int(request.url.params["page"])
            pages.append(page)
            if page == 0:
                return httpx.Response(200, json={"tasks": [
                    task_json(f"bad{i}") for i in range(100)
                ]})
            return httpx.Response(200, json={"tasks": [task_json("good")]})

        tasks = build(handler).finished_tasks_since(0)
        assert pages == [0, 1]
        assert [t.id for t in tasks] == ["good"]


class TestRateLimitReset:
    """ClickUp documents X-RateLimit-Reset, a Unix timestamp, and not
    Retry-After (checked 2026-09-13). Reading only Retry-After made every 429
    wait 5 s, and three of them gave up well inside a 60 s window."""

    def waited(self, monkeypatch, headers) -> float:
        slept: list[float] = []
        monkeypatch.setattr("clickup.client.time.sleep", slept.append)
        answers = iter([httpx.Response(429, headers=headers, json={}),
                        httpx.Response(200, json={"tasks": []})])
        build(lambda request: next(answers)).finished_tasks_since(0)
        # The first sleep is the 429 wait; the one after it is the retry's backoff.
        return slept[0]

    def test_the_reset_is_waited_for(self, monkeypatch):
        reset = int(time.time()) + 30
        assert 28 <= self.waited(monkeypatch, {"X-RateLimit-Reset": str(reset)}) <= 30

    def test_a_reset_in_milliseconds_is_read_as_such(self, monkeypatch):
        reset = int((time.time() + 30) * 1000)
        assert 28 <= self.waited(monkeypatch, {"X-RateLimit-Reset": str(reset)}) <= 30

    def test_a_reset_already_past_still_waits_a_second(self, monkeypatch):
        reset = int(time.time()) - 100
        assert self.waited(monkeypatch, {"X-RateLimit-Reset": str(reset)}) == 1.0

    def test_a_reset_far_off_is_capped(self, monkeypatch):
        reset = int(time.time()) + 10_000
        assert self.waited(monkeypatch, {"X-RateLimit-Reset": str(reset)}) == 120.0

    def test_retry_after_wins_when_both_are_sent(self, monkeypatch):
        headers = {"Retry-After": "7", "X-RateLimit-Reset": str(int(time.time()) + 90)}
        assert self.waited(monkeypatch, headers) == 7.0

    def test_neither_header_falls_back_to_five_seconds(self, monkeypatch):
        assert self.waited(monkeypatch, {}) == 5.0


class TestTheTokenStaysWithClickUp:
    """A file added through a cloud picker sits on the attachment list with its
    provider's URL, and the client's default headers carry a token that reads
    and writes the whole workspace."""

    def authorization_seen(self, url):
        seen = {}

        def handler(request):
            if "/task/" in str(request.url):
                seen["api"] = request.headers.get("authorization")
                return httpx.Response(200, json=task_json("t1", attachments=[{
                    "id": "a1", "title": "Q3 Report.pdf", "extension": "pdf",
                    "size": 10, "url": url}]))
            seen["file"] = request.headers.get("authorization")
            return httpx.Response(200, content=b"%PDF-1.7 payload")

        assert build(handler).download_attachment("t1", "a1") == b"%PDF-1.7 payload"
        return seen

    def test_a_picker_files_host_never_sees_the_token(self):
        seen = self.authorization_seen("https://drive.google.com/file/d/abc/view")
        assert seen["api"] == "pk_test_token"
        assert seen["file"] is None

    def test_a_clickup_upload_still_carries_it(self):
        seen = self.authorization_seen("https://t1.p.clickup-attachments.com/t1/u/r.pdf")
        assert seen["file"] == "pk_test_token"


class TestAnOversizedDownload:
    def test_says_so_in_its_type_and_is_not_retried(self):
        """The poll can then keep the last indexed version instead of treating
        a file that will be too large every time as an outage."""
        downloads = {"n": 0}

        def handler(request):
            if "/task/" in str(request.url):
                return httpx.Response(200, json=task_json(
                    "t1", attachments=[{"id": "a1", "title": "r.pdf",
                                        "extension": "pdf", "size": 0,
                                        "url": "https://files/blob"}]))
            downloads["n"] += 1
            return httpx.Response(200, content=b"x" * 5000)

        with pytest.raises(AttachmentTooLarge, match="exceeded 100 bytes"):
            build(handler).download_attachment("t1", "a1", max_bytes=100)
        assert downloads["n"] == 1
        # /attachment catches ClickUpError; the subclass keeps that working.
        assert issubclass(AttachmentTooLarge, ClickUpError)


def comment_json(number):
    return {"id": f"c{number}", "comment_text": f"comment {number}",
            "user": {"username": "ana"}, "date": str(number * 1000), "reply_count": 0}


class TestCommentPaging:
    """ClickUp returns a task's 25 newest comments and nothing older unless
    asked (API reference, checked 2026-09-13). Two sampled tasks sat at
    exactly 25, and a thread read short marked its older links removed."""

    def test_a_thread_past_one_page_comes_back_whole_and_oldest_first(self):
        asked = []

        def handler(request):
            params = dict(request.url.params)
            asked.append(params)
            if "start" not in params:
                return httpx.Response(200, json={
                    "comments": [comment_json(n) for n in range(30, 5, -1)]})
            assert params == {"start": "6000", "start_id": "c6"}
            # The boundary comment again, as an inclusive cursor would send it.
            return httpx.Response(200, json={
                "comments": [comment_json(n) for n in range(6, 0, -1)]})

        comments = build(handler).comments_for("t1")
        assert [c.id for c in comments] == [f"c{n}" for n in range(1, 31)]
        assert len(asked) == 2

    def test_replies_that_cannot_be_read_raise_rather_than_vanish(self):
        """A thread saved without its replies was diffed as though they had
        been deleted: rewritten, their links marked removed, their files pruned."""
        def handler(request):
            if str(request.url).endswith("/reply"):
                return httpx.Response(500)
            return httpx.Response(200, json={
                "comments": [{**comment_json(1), "reply_count": 2}]})

        with pytest.raises(httpx.HTTPStatusError):
            build(handler).comments_for("t1")

    def test_a_short_thread_is_still_one_request(self):
        asked = []

        def handler(request):
            asked.append(dict(request.url.params))
            return httpx.Response(200, json={"comments": [comment_json(1)]})

        assert [c.id for c in build(handler).comments_for("t1")] == ["c1"]
        assert asked == [{}]

    def test_a_page_that_fails_raises_rather_than_returning_the_newest(self):
        def handler(request):
            if "start" not in request.url.params:
                return httpx.Response(200, json={
                    "comments": [comment_json(n) for n in range(30, 5, -1)]})
            return httpx.Response(500)

        with pytest.raises(httpx.HTTPStatusError):
            build(handler).comments_for("t1")

    def test_a_cursor_the_api_ignores_is_an_error(self):
        def handler(request):
            return httpx.Response(200, json={
                "comments": [comment_json(n) for n in range(30, 5, -1)]})

        with pytest.raises(ClickUpError, match="did not advance"):
            build(handler).comments_for("t1")
