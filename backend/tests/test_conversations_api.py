"""Conversations end to end, over HTTP, against a real PostgreSQL.

Skipped when no database is reachable:

    docker compose up -d postgres
    docker compose exec -T postgres psql -U vault -d vault_db < src/db/auth.sql
    docker compose exec -T postgres psql -U vault -d vault_db < src/db/conversations.sql

The half of this file that matters is TestIsolation. Everything else checks
that the feature works; that class checks that one consultant cannot read,
rename or delete another consultant's questions, which on a corpus of
client-confidential material is the difference between a product and an
incident.
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)


def database_is_up() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.conversations')")
            if cur.fetchone()[0] is None:
                return False
            # The old chunks.sql shape cannot hold a user id. Better to skip than
            # to fail with a cast error that looks like a code bug.
            cur.execute(
                """
                SELECT data_type FROM information_schema.columns
                 WHERE table_name = 'conversations' AND column_name = 'user_id'
                """
            )
            return cur.fetchone()[0] == "uuid"
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not database_is_up(),
    reason="no PostgreSQL with conversations.sql applied at TEST_DATABASE_URL",
)

DOMAIN = "example-test.com"
PASSWORD = "CorrectHorse42x"


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DSN)

    from auth import config

    monkeypatch.setattr(config, "ALLOWED_EMAIL_DOMAINS", frozenset({DOMAIN}))
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    monkeypatch.setattr(config, "BOOTSTRAP_FIRST_USER_AS_ADMIN", False)


@pytest.fixture
def app(monkeypatch):
    from auth import service as auth_service
    from auth.passwords import Argon2Hasher
    from auth.router import router as auth_router
    from conversations.router import router as conversations_router

    auth_service.set_service(
        auth_service.AuthService(
            hasher=Argon2Hasher(time_cost=1, memory_kib=8192, parallelism=1),
        )
    )

    application = FastAPI()
    application.include_router(auth_router)
    application.include_router(conversations_router)
    yield application

    auth_service.set_service(None)


@pytest.fixture
def created_users():
    """Accounts made during a test, removed afterwards.

    The cascade takes their conversations and messages with them, which is
    itself worth having exercised on every run.
    """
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


def sign_in(app, created_users) -> TestClient:
    """A fresh client with its own account, signed in."""
    email = f"conv-{uuid.uuid4().hex[:12]}@{DOMAIN}"
    created_users.append(email)

    client = TestClient(app)
    # Signing up opens the session, so there is no separate login step.
    assert (
        client.post(
            "/api/auth/signup",
            json={"email": email, "password": PASSWORD, "fullName": "Conv Tester"},
        ).status_code
        == 201
    )
    return client


def csrf(client) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("vault_csrf") or ""}


@pytest.fixture
def client(app, created_users):
    return sign_in(app, created_users)


def signed_in_user_id(client) -> str:
    """The account behind this client, for the calls that scope by user."""
    response = client.get("/api/auth/me")
    assert response.status_code == 200, response.text
    return response.json()["user"]["id"]


def create(client, title="A question about workflows") -> str:
    response = client.post(
        "/api/conversations", json={"title": title}, headers=csrf(client)
    )
    assert response.status_code == 201, response.text
    return response.json()["conversation"]["id"]


class TestListing:
    def test_a_new_account_has_none(self, client):
        assert client.get("/api/conversations").json()["conversations"] == []

    def test_a_created_conversation_appears(self, client):
        create(client, "Deal stage question")

        conversations = client.get("/api/conversations").json()["conversations"]

        assert len(conversations) == 1
        assert conversations[0]["title"] == "Deal stage question"
        assert conversations[0]["messageCount"] == 0

    def test_the_title_is_tidied_before_it_is_stored(self, client):
        create(client, "  spaced   out\ntitle  ")
        assert (
            client.get("/api/conversations").json()["conversations"][0]["title"]
            == "spaced out title"
        )

    def test_signing_out_takes_the_list_with_it(self, client):
        create(client)
        client.post("/api/auth/logout", headers=csrf(client))

        assert client.get("/api/conversations").status_code == 401


class TestTranscript:
    def test_a_new_conversation_has_no_messages(self, client):
        conversation_id = create(client)

        body = client.get(f"/api/conversations/{conversation_id}").json()

        assert body["conversation"]["messages"] == []

    def test_turns_come_back_in_order(self, client):
        from conversations import service

        conversation_id = create(client)
        service.record_question(conversation_id, question="First question")
        service.record_answer(conversation_id, answer="First answer")
        service.record_question(conversation_id, question="Second question")

        messages = client.get(f"/api/conversations/{conversation_id}").json()[
            "conversation"
        ]["messages"]

        assert [m["body"] for m in messages] == [
            "First question",
            "First answer",
            "Second question",
        ]
        assert [m["turnIndex"] for m in messages] == [0, 1, 2]
        assert [m["author"] for m in messages] == ["user", "assistant", "user"]

    def test_citations_survive_the_round_trip(self, client):
        from conversations import service

        conversation_id = create(client)
        service.record_question(conversation_id, question="Q")
        service.record_answer(
            conversation_id,
            answer="A",
            sources=[{"id": 1, "title": "Workflows", "source": "internal", "url": "u"}],
        )

        messages = client.get(f"/api/conversations/{conversation_id}").json()[
            "conversation"
        ]["messages"]

        assert messages[1]["sources"][0]["title"] == "Workflows"

    def test_a_missing_conversation_is_a_404(self, client):
        assert (
            client.get(f"/api/conversations/{uuid.uuid4()}").status_code == 404
        )

    def test_a_malformed_id_is_a_404_not_a_500(self, client):
        """It reaches the database as a bad uuid cast, and must not surface as
        an unhandled error."""
        assert client.get("/api/conversations/not-a-uuid").status_code in (404, 503)


class TestMessages:
    def test_an_answer_with_no_text_is_not_stored(self, client):
        """An empty assistant row renders as the system having said nothing,
        which is a different claim from having failed."""
        from conversations import service

        conversation_id = create(client)
        service.record_question(conversation_id, question="Q")

        assert service.record_answer(conversation_id, answer="   ") is None
        assert (
            len(
                client.get(f"/api/conversations/{conversation_id}").json()[
                    "conversation"
                ]["messages"]
            )
            == 1
        )

    def test_a_partial_answer_is_stored_and_marked(self, client):
        """Kept, because half an answer is worth reading. Marked, because it
        must never be redisplayed as a whole one."""
        from conversations import service

        conversation_id = create(client)
        service.record_question(conversation_id, question="Q")
        service.record_answer(
            conversation_id, answer="Half an ans", error="client_disconnected"
        )

        messages = client.get(f"/api/conversations/{conversation_id}").json()[
            "conversation"
        ]["messages"]

        assert messages[1]["body"] == "Half an ans"
        assert messages[1]["error"] == "client_disconnected"

    def test_an_attachment_is_recorded_on_the_question(self, client):
        from conversations import service

        conversation_id = create(client)
        service.record_question(
            conversation_id,
            question="What does this report say",
            attachment={"name": "audit.pdf", "size": 1024},
        )

        messages = client.get(f"/api/conversations/{conversation_id}").json()[
            "conversation"
        ]["messages"]

        assert messages[0]["attachment"] == {"name": "audit.pdf", "size": 1024}

    def test_turn_indexes_do_not_collide(self, client):
        """The UNIQUE constraint is what makes this safe. Sequential here, but
        the store's retry is what handles two at once."""
        from conversations import service

        conversation_id = create(client)
        for index in range(10):
            service.record_question(conversation_id, question=f"Q{index}")

        messages = client.get(f"/api/conversations/{conversation_id}").json()[
            "conversation"
        ]["messages"]
        assert [m["turnIndex"] for m in messages] == list(range(10))


class TestHistoryForPrompt:
    def test_is_the_shape_the_planner_expects(self, client):
        from conversations import service

        conversation_id = create(client)
        service.record_question(
            conversation_id, question="What are workflows", source="documents"
        )
        service.record_answer(
            conversation_id, answer="They automate things", source="documents"
        )

        history = service.history_for_prompt(conversation_id, user_id=signed_in_user_id(client))

        assert history == [
            {"role": "user", "content": "What are workflows"},
            {"role": "assistant", "content": "They automate things"},
        ]

    def test_is_capped_at_the_recent_turns(self, client):
        """A whole transcript would push the retrieved evidence out of the
        context window, which is the opposite of helping."""
        from conversations import service

        conversation_id = create(client)
        for index in range(20):
            service.record_question(
                conversation_id, question=f"Q{index}", source="documents"
            )

        history = service.history_for_prompt(conversation_id, user_id=signed_in_user_id(client))

        assert len(history) == service.HISTORY_TURNS
        # The recent ones, which are the turns that disambiguate a follow-up.
        assert history[-1]["content"] == "Q19"

    def test_reads_forwards(self, client):
        from conversations import service

        conversation_id = create(client)
        service.record_question(conversation_id, question="First", source="documents")
        service.record_question(conversation_id, question="Second", source="documents")

        history = service.history_for_prompt(conversation_id, user_id=signed_in_user_id(client))
        assert [item["content"] for item in history] == ["First", "Second"]

    def test_a_clickup_exchange_is_kept_from_the_planner(self, client):
        """The planner is a Claude call. A `/clickup` answer was written from
        ClickUp work and the question names the task; neither may be shown to
        it as context for the next plain question in the same thread."""
        from conversations import service

        conversation_id = create(client)
        service.record_question(
            conversation_id, question="What are workflows", source="documents"
        )
        service.record_answer(
            conversation_id, answer="They automate things", source="documents"
        )
        service.record_question(
            conversation_id,
            question="/clickup what did the report recommend",
            source="clickup",
        )
        service.record_answer(
            conversation_id,
            answer="It recommended moving the pipeline",
            source="clickup",
        )

        history = service.history_for_prompt(conversation_id, user_id=signed_in_user_id(client))

        assert history == [
            {"role": "user", "content": "What are workflows"},
            {"role": "assistant", "content": "They automate things"},
        ]

    def test_every_local_source_is_kept_from_the_planner(self, client):
        from conversations import service
        from orchestration.commands import LOCAL_SOURCES

        conversation_id = create(client)
        for source in sorted(LOCAL_SOURCES):
            service.record_question(
                conversation_id, question=f"asked of {source}", source=source
            )
            service.record_answer(
                conversation_id, answer=f"answered from {source}", source=source
            )

        assert service.history_for_prompt(conversation_id, user_id=signed_in_user_id(client)) == []

    def test_a_turn_with_no_recorded_source_is_kept_from_the_planner(self, client):
        """Every turn written before sources were recorded, and any caller that
        forgets to say. Unknown reads as local, never as the corpus."""
        from conversations import service

        conversation_id = create(client)
        service.record_question(conversation_id, question="From before")
        service.record_answer(conversation_id, answer="Also from before")

        assert service.history_for_prompt(conversation_id, user_id=signed_in_user_id(client)) == []

    def test_the_cap_counts_only_what_the_planner_may_see(self, client):
        """Six turns it may use, not six turns minus the ones it may not."""
        from conversations import service

        conversation_id = create(client)
        for index in range(service.HISTORY_TURNS):
            service.record_question(
                conversation_id, question=f"/comments W{index}", source="comments"
            )
        for index in range(3):
            service.record_question(
                conversation_id, question=f"Q{index}", source="documents"
            )

        history = service.history_for_prompt(conversation_id, user_id=signed_in_user_id(client))

        assert [item["content"] for item in history] == ["Q0", "Q1", "Q2"]

    def test_the_transcript_still_shows_everything(self, client):
        """Kept from the planner is not deleted. The person reads their own
        ClickUp answers back like any other turn."""
        from conversations import service

        conversation_id = create(client)
        service.record_question(
            conversation_id, question="/clickup what was delivered", source="clickup"
        )
        service.record_answer(conversation_id, answer="A migration", source="clickup")

        messages = client.get(f"/api/conversations/{conversation_id}").json()[
            "conversation"
        ]["messages"]
        assert [m["body"] for m in messages] == [
            "/clickup what was delivered",
            "A migration",
        ]


class TestDelete:
    def test_deletes(self, client):
        conversation_id = create(client)

        assert (
            client.delete(
                f"/api/conversations/{conversation_id}", headers=csrf(client)
            ).status_code
            == 200
        )
        assert client.get("/api/conversations").json()["conversations"] == []

    def test_deleting_takes_the_messages_with_it(self, client):
        """The cascade. A conversation deleted on request must not leave the
        questions behind in a table nobody looks at."""
        from conversations import service

        conversation_id = create(client)
        service.record_question(conversation_id, question="Client name in here")

        client.delete(f"/api/conversations/{conversation_id}", headers=csrf(client))

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM messages WHERE conversation_id = %s",
                (conversation_id,),
            )
            assert cur.fetchone()[0] == 0

    def test_deleting_twice_is_a_404_the_second_time(self, client):
        conversation_id = create(client)

        first = client.delete(
            f"/api/conversations/{conversation_id}", headers=csrf(client)
        )
        second = client.delete(
            f"/api/conversations/{conversation_id}", headers=csrf(client)
        )

        assert first.status_code == 200
        assert second.status_code == 404

    def test_a_delete_without_the_csrf_header_is_refused(self, client):
        conversation_id = create(client)
        assert (
            client.delete(f"/api/conversations/{conversation_id}").status_code == 403
        )
        # And the conversation is still there.
        assert client.get(f"/api/conversations/{conversation_id}").status_code == 200

    def test_nothing_edits_a_conversation(self, client):
        """Renaming and archiving are not built. Pinned so the endpoints are
        not reintroduced by accident: a title that can be changed through the
        API is a decision, not a side effect."""
        conversation_id = create(client)

        response = client.patch(
            f"/api/conversations/{conversation_id}",
            json={"title": "Renamed"},
            headers=csrf(client),
        )

        assert response.status_code == 405


class TestIsolation:
    """One consultant must not reach another's questions.

    Every case here is the same shape: an id that is real, held by someone who
    does not own it. The answer is always 404, never 403, because 403 confirms
    the conversation exists.
    """

    @pytest.fixture
    def other(self, app, created_users):
        return sign_in(app, created_users)

    def test_a_list_shows_only_your_own(self, client, other):
        create(client, "Mine")
        create(other, "Theirs")

        mine = client.get("/api/conversations").json()["conversations"]
        theirs = other.get("/api/conversations").json()["conversations"]

        assert [c["title"] for c in mine] == ["Mine"]
        assert [c["title"] for c in theirs] == ["Theirs"]

    def test_you_cannot_read_someone_elses(self, client, other):
        theirs = create(other, "Theirs")

        response = client.get(f"/api/conversations/{theirs}")

        assert response.status_code == 404
        assert "Theirs" not in response.text

    def test_you_cannot_delete_someone_elses(self, client, other):
        theirs = create(other, "Theirs")

        response = client.delete(
            f"/api/conversations/{theirs}", headers=csrf(client)
        )

        assert response.status_code == 404
        assert other.get(f"/api/conversations/{theirs}").status_code == 200

    def test_you_cannot_write_a_turn_into_someone_elses(self, client, other):
        """The check `/api/ask` runs before it starts streaming. Writing a
        question into a stranger's thread would leak it to them."""
        from conversations import service
        from conversations.service import ConversationNotFound

        theirs = create(other, "Theirs")
        me = client.get("/api/auth/me").json()["user"]["id"]

        with pytest.raises(ConversationNotFound):
            service.resolve_target(
                conversation_id=theirs, user_id=me, question="Sneak", title=None
            )

    def test_you_cannot_read_a_strangers_turns_into_your_prompt(
        self, client, other
    ):
        """The second lock on the door `resolve_target` already guards.

        `history_for_prompt` feeds the planner directly, so an id belonging to
        someone else would put their work into this person's prompt. The
        query scopes by account rather than trusting that the caller checked.
        """
        from conversations import service

        theirs = create(other, "Theirs")
        service.record_question(theirs, question="Our margin on Acme", source="documents")
        service.record_answer(theirs, answer="It is 32 percent", source="documents")

        assert service.history_for_prompt(theirs, user_id=signed_in_user_id(other))
        assert service.history_for_prompt(theirs, user_id=signed_in_user_id(client)) == []

    def test_an_unknown_conversation_and_a_stranger_s_look_identical(
        self, client, other
    ):
        """Otherwise the API is a way to test whether a conversation id is
        real, one guess at a time."""
        theirs = create(other, "Theirs")

        stranger = client.get(f"/api/conversations/{theirs}")
        missing = client.get(f"/api/conversations/{uuid.uuid4()}")

        assert stranger.status_code == missing.status_code == 404
        assert stranger.json() == missing.json()


class TestAuthentication:
    def test_every_endpoint_needs_a_session(self, app):
        anonymous = TestClient(app)
        conversation_id = str(uuid.uuid4())

        assert anonymous.get("/api/conversations").status_code == 401
        assert anonymous.post("/api/conversations", json={}).status_code == 401
        assert anonymous.get(f"/api/conversations/{conversation_id}").status_code == 401
        assert (
            anonymous.delete(f"/api/conversations/{conversation_id}").status_code == 401
        )
