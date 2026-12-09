"""What /api/ask writes to the transcript, and what it reads back out of it.

The graph is replaced with a stub. This file is not testing retrieval or
generation; it is testing that a turn is recorded before the answer is
attempted, that the answer is recorded after, and that the next question in the
same thread arrives at the planner with the previous turns attached. All three
are invisible from the outside until they are wrong.

Skipped when no database is reachable, like the other integration files.
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)


def database_is_up() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT data_type FROM information_schema.columns
                 WHERE table_name = 'conversations' AND column_name = 'user_id'
                """
            )
            row = cur.fetchone()
            return row is not None and row[0] == "uuid"
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not database_is_up(),
    reason="no PostgreSQL with conversations.sql applied at TEST_DATABASE_URL",
)

DOMAIN = "example-test.com"
PASSWORD = "CorrectHorse42x"


class StubGraph:
    """Stands in for the compiled LangGraph.

    Emits the same event shapes the real graph emits, records the state it was
    handed so a test can assert on the history, and can be told to fail partway
    through so the interrupted path is exercised too.
    """

    def __init__(
        self,
        *,
        answer: str = "A grounded answer.",
        fail_after: int | None = None,
        contextualized: str | None = None,
    ):
        self.answer = answer
        self.fail_after = fail_after
        # When set, the stub reports a plan node the way the real graph does,
        # which is what renames a new conversation.
        self.contextualized = contextualized
        self.seen_states: list[dict] = []

    async def astream(self, state, **_kwargs):
        self.seen_states.append(dict(state))

        if self.contextualized is not None:
            yield {
                "type": "updates",
                "data": {"plan": {"contextualized_question": self.contextualized}},
            }

        yield {
            "type": "custom",
            "data": {
                "event": "sources",
                "data": {
                    "sources": [
                        {"id": 1, "title": "Workflows", "source": "internal", "url": "u"}
                    ]
                },
            },
        }

        for index, piece in enumerate(self.answer.split(" ")):
            if self.fail_after is not None and index >= self.fail_after:
                raise RuntimeError("graph blew up")
            yield {
                "type": "custom",
                "data": {"event": "token", "data": {"text": piece + " "}},
            }

        yield {"type": "updates", "data": {"final_stream": {"final_answer": self.answer}}}


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DSN)

    from auth import config

    monkeypatch.setattr(config, "ALLOWED_EMAIL_DOMAINS", frozenset({DOMAIN}))
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    monkeypatch.setattr(config, "BOOTSTRAP_FIRST_USER_AS_ADMIN", False)


@pytest.fixture
def graph(monkeypatch):
    import api

    stub = StubGraph()
    monkeypatch.setattr(api, "compiled_graph", stub)
    return stub


@pytest.fixture
def created_users():
    emails: list[str] = []
    yield emails
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        for email in emails:
            cur.execute("DELETE FROM users WHERE email = %s", (email,))
            cur.execute("DELETE FROM auth_events WHERE email = %s", (email,))
        conn.commit()


@pytest.fixture(autouse=True)
def clear_ip_limits():
    yield
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM auth_rate_limits")
        conn.commit()


@pytest.fixture
def client(monkeypatch, created_users):
    import api
    from auth import service as auth_service
    from auth.passwords import Argon2Hasher

    auth_service.set_service(
        auth_service.AuthService(
            hasher=Argon2Hasher(time_cost=1, memory_kib=8192, parallelism=1),
        )
    )

    email = f"ask-{uuid.uuid4().hex[:12]}@{DOMAIN}"
    created_users.append(email)

    test_client = TestClient(api.app)
    test_client.post(
        "/api/auth/signup",
        json={"email": email, "password": PASSWORD, "fullName": "Ask Tester"},
    )
    assert (
        test_client.post(
            "/api/auth/login", json={"email": email, "password": PASSWORD}
        ).status_code
        == 200
    )

    yield test_client
    auth_service.set_service(None)


def ask(client, question: str, conversation_id: str | None = None, **extra) -> list[str]:
    """Send a question and return the raw SSE blocks."""
    payload: dict = {"question": question, **extra}
    if conversation_id:
        payload["conversation_id"] = conversation_id

    response = client.post(
        "/api/ask",
        json=payload,
        headers={"X-CSRF-Token": client.cookies.get("vault_csrf") or ""},
    )
    assert response.status_code == 200, response.text
    return [block for block in response.text.split("\n\n") if block.strip()]


def conversation_id_from(blocks: list[str]) -> str:
    import json

    for block in blocks:
        if block.startswith("event: conversation"):
            data = block.split("data: ", 1)[1]
            return json.loads(data)["conversation_id"]
    raise AssertionError(f"no conversation event in {blocks}")


def transcript(client, conversation_id: str) -> list[dict]:
    return client.get(f"/api/conversations/{conversation_id}").json()["conversation"][
        "messages"
    ]


class TestFirstQuestion:
    def test_creates_a_conversation_and_says_so(self, client, graph):
        blocks = ask(client, "What is a workflow")

        assert any(block.startswith("event: conversation") for block in blocks)
        assert '"created": true' in "".join(blocks)

    def test_the_conversation_event_comes_before_any_token(self, client, graph):
        """The browser needs the id to file the answer, and it needs it early
        enough that a fast first token cannot land somewhere else first."""
        blocks = ask(client, "What is a workflow")

        events = [block.split("\n")[0] for block in blocks]
        assert events.index("event: conversation") < events.index("event: token")

    def test_the_question_and_answer_are_both_stored(self, client, graph):
        blocks = ask(client, "What is a workflow")

        messages = transcript(client, conversation_id_from(blocks))

        assert [m["author"] for m in messages] == ["user", "assistant"]
        assert messages[0]["body"] == "What is a workflow"
        assert messages[1]["body"].strip() == graph.answer

    def test_the_citations_are_stored_with_the_answer(self, client, graph):
        blocks = ask(client, "What is a workflow")

        messages = transcript(client, conversation_id_from(blocks))

        assert messages[1]["sources"][0]["title"] == "Workflows"

    def test_the_title_comes_from_the_client_when_it_sends_one(self, client, graph):
        blocks = ask(client, "What is a workflow", title="Workflow basics")

        summary = client.get("/api/conversations").json()["conversations"][0]
        assert summary["id"] == conversation_id_from(blocks)
        assert summary["title"] == "Workflow basics"

    def test_and_is_derived_when_it_does_not(self, client, graph):
        ask(client, "What is a workflow")

        assert (
            client.get("/api/conversations").json()["conversations"][0]["title"]
            == "What is a workflow"
        )

    def test_the_latency_is_recorded(self, client, graph):
        blocks = ask(client, "What is a workflow")
        conversation_id = conversation_id_from(blocks)

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT latency_ms, model FROM messages
                 WHERE conversation_id = %s AND role = 'assistant'
                """,
                (conversation_id,),
            )
            latency, model = cur.fetchone()

        assert latency is not None and latency >= 0
        assert model


class TestFollowUp:
    def test_a_second_question_joins_the_same_conversation(self, client, graph):
        first = conversation_id_from(ask(client, "What is a workflow"))

        second = conversation_id_from(
            ask(client, "And the second one?", conversation_id=first)
        )

        assert second == first
        assert len(transcript(client, first)) == 4

    def test_the_second_question_carries_the_first_exchange_as_history(
        self, client, graph
    ):
        """The point of the whole feature. The plan node already contextualizes
        against prior turns; until these tables were wired up nothing gave it
        any, so "and the second one" could not be resolved."""
        conversation_id = conversation_id_from(ask(client, "What is a workflow"))

        ask(client, "And the second one?", conversation_id=conversation_id)

        history = graph.seen_states[-1].get("history")
        assert history == [
            {"role": "user", "content": "What is a workflow"},
            {"role": "assistant", "content": graph.answer},
        ]

    def test_the_first_question_has_no_history(self, client, graph):
        """Nothing came before it, and an empty list is not the same as the
        question being handed to itself as context."""
        ask(client, "What is a workflow")

        assert not graph.seen_states[-1].get("history")

    def test_the_current_question_is_not_in_its_own_history(self, client, graph):
        conversation_id = conversation_id_from(ask(client, "First"))

        ask(client, "Second", conversation_id=conversation_id)

        history = graph.seen_states[-1].get("history") or []
        assert "Second" not in [item["content"] for item in history]

    def test_a_clickup_turn_never_reaches_the_planner_as_history(self, client, graph):
        """A `/clickup` answer is written from ClickUp work. The next plain
        question in the same thread must not hand it to Claude as context."""
        conversation_id = conversation_id_from(ask(client, "What is a workflow"))
        ask(
            client,
            "/clickup what did the report recommend",
            conversation_id=conversation_id,
        )

        ask(client, "And the second one?", conversation_id=conversation_id)

        assert graph.seen_states[-1].get("history") == [
            {"role": "user", "content": "What is a workflow"},
            {"role": "assistant", "content": graph.answer},
        ]
        # The exchange is still in the transcript, where the person reads it.
        assert len(transcript(client, conversation_id)) == 6

    def test_a_local_question_gets_no_history(self, client, graph):
        """Nothing on the local path reads one, and there is no planner there
        to give it to."""
        conversation_id = conversation_id_from(ask(client, "What is a workflow"))

        ask(client, "/comments what did the client say", conversation_id=conversation_id)

        assert graph.seen_states[-1]["source"] == "comments"
        assert not graph.seen_states[-1].get("history")

    def test_both_halves_of_a_turn_are_stored_with_their_source(self, client, graph):
        conversation_id = conversation_id_from(
            ask(client, "/clickup what did the report recommend")
        )

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT role, metadata->>'source' FROM messages
                 WHERE conversation_id = %s ORDER BY turn_index
                """,
                (conversation_id,),
            )
            assert cur.fetchall() == [("user", "clickup"), ("assistant", "clickup")]

    def test_a_conversation_that_is_not_yours_is_refused(self, client, graph, monkeypatch, created_users):
        """And refused before anything is written into it."""
        import api

        mine = conversation_id_from(ask(client, "Mine"))

        other_email = f"ask-{uuid.uuid4().hex[:12]}@{DOMAIN}"
        created_users.append(other_email)
        other = TestClient(api.app)
        other.post(
            "/api/auth/signup",
            json={"email": other_email, "password": PASSWORD, "fullName": "Other"},
        )
        other.post("/api/auth/login", json={"email": other_email, "password": PASSWORD})

        response = other.post(
            "/api/ask",
            json={"question": "Sneaking in", "conversation_id": mine},
            headers={"X-CSRF-Token": other.cookies.get("vault_csrf") or ""},
        )

        assert "not_found" in response.text
        # Nothing was written into the conversation that was not theirs.
        assert [m["body"] for m in transcript(client, mine)] == [
            "Mine",
            "A grounded answer.",
        ]


class TestInterruptedAnswer:
    def test_the_question_survives_a_graph_failure(self, client, monkeypatch):
        """Written before the graph runs, precisely so this holds."""
        import api

        monkeypatch.setattr(api, "compiled_graph", StubGraph(fail_after=0))

        blocks = ask(client, "What is a workflow")
        messages = transcript(client, conversation_id_from(blocks))

        assert [m["author"] for m in messages] == ["user"]
        assert messages[0]["body"] == "What is a workflow"

    def test_a_partial_answer_is_kept_and_marked(self, client, monkeypatch):
        import api

        monkeypatch.setattr(api, "compiled_graph", StubGraph(fail_after=2))

        blocks = ask(client, "What is a workflow")
        messages = transcript(client, conversation_id_from(blocks))

        assert len(messages) == 2
        assert messages[1]["body"].strip() == "A grounded"
        # Never redisplayed as a complete answer.
        assert messages[1]["error"] == "RuntimeError"


class TestWithoutASession:
    def test_nothing_is_persisted_when_the_gate_is_off(self, client, graph, monkeypatch):
        """With AUTH_ENFORCE off there is nobody to own a conversation, so the
        answer streams and nothing is written. The endpoint behaves as it did
        before conversations existed."""
        import api
        from auth import config

        monkeypatch.setattr(config, "ENFORCE", False)

        anonymous = TestClient(api.app)
        response = anonymous.post("/api/ask", json={"question": "Anonymous question"})

        assert response.status_code == 200
        assert "event: conversation" not in response.text


def title_of(client, conversation_id: str) -> str:
    for summary in client.get("/api/conversations").json()["conversations"]:
        if summary["id"] == conversation_id:
            return summary["title"]
    raise AssertionError(f"{conversation_id} is not in the list")


class TestTitleFromThePlan:
    def test_a_new_conversation_is_named_after_the_contextualized_question(
        self, client, monkeypatch
    ):
        import api

        monkeypatch.setattr(
            api,
            "compiled_graph",
            StubGraph(contextualized="how do workflows enroll contacts?"),
        )

        blocks = ask(client, "workflows?", title="Workflows")

        assert any(block.startswith("event: title") for block in blocks)
        assert (
            title_of(client, conversation_id_from(blocks))
            == "How do workflows enroll contacts"
        )

    def test_a_follow_up_does_not_rename_it(self, client, monkeypatch):
        import api

        monkeypatch.setattr(
            api, "compiled_graph", StubGraph(contextualized="What is a workflow")
        )
        conversation_id = conversation_id_from(ask(client, "What is a workflow"))

        monkeypatch.setattr(
            api, "compiled_graph", StubGraph(contextualized="Something else entirely")
        )
        blocks = ask(client, "And the second one?", conversation_id=conversation_id)

        assert not any(block.startswith("event: title") for block in blocks)
        assert title_of(client, conversation_id) == "What is a workflow"

    def test_without_a_plan_the_browser_title_stays(self, client, graph):
        """A local command never reaches the planner, and neither does the
        default stub."""
        blocks = ask(client, "What is a workflow", title="Workflow basics")

        assert not any(block.startswith("event: title") for block in blocks)
        assert title_of(client, conversation_id_from(blocks)) == "Workflow basics"


class TestSearch:
    def test_finds_a_conversation_by_what_was_said_in_it(self, client, graph):
        conversation_id = conversation_id_from(
            ask(client, "What is a workflow", title="Basics")
        )

        results = client.get(
            "/api/conversations/search", params={"q": "grounded"}
        ).json()["results"]

        assert [result["id"] for result in results] == [conversation_id]
        assert "grounded" in results[0]["snippet"].lower()

    def test_finds_one_by_its_title_alone(self, client, graph):
        conversation_id = conversation_id_from(
            ask(client, "What is a workflow", title="Renewal planning")
        )

        results = client.get(
            "/api/conversations/search", params={"q": "renewal"}
        ).json()["results"]

        assert [result["id"] for result in results] == [conversation_id]
        assert results[0]["snippet"] is None

    def test_a_percent_sign_is_a_character_not_a_wildcard(self, client, graph):
        ask(client, "What is a workflow")

        results = client.get(
            "/api/conversations/search", params={"q": "%%"}
        ).json()["results"]

        assert results == []

    def test_someone_elses_conversations_are_not_searched(
        self, client, graph, created_users
    ):
        import api

        ask(client, "What is a workflow", title="Mine")

        other_email = f"ask-{uuid.uuid4().hex[:12]}@{DOMAIN}"
        created_users.append(other_email)
        other = TestClient(api.app)
        other.post(
            "/api/auth/signup",
            json={"email": other_email, "password": PASSWORD, "fullName": "Other"},
        )
        other.post("/api/auth/login", json={"email": other_email, "password": PASSWORD})

        results = other.get(
            "/api/conversations/search", params={"q": "grounded"}
        ).json()["results"]

        assert results == []
