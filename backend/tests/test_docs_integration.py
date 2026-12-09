"""Combined document retrieval, writes, and the real API/graph against PostgreSQL.

Embeddings and answer generation are deterministic here; PostgreSQL, the row
writer, hybrid ranking, command parsing, graph, authentication, and transcript
storage are real. Existing pipeline integration tests cover actual embedding.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient

from ingestion_pipeline.load_rows import delete_rows, write_rows
from orchestration.commands import LOCAL_SOURCES, PLANNER_SOURCES, parse_command
from orchestration.local_request import LocalRequestError, parse_local_request
from orchestration.nodes.local_answer import where_for
from retrieve.hybrid_retriever import HybridRetriever

DSN = os.environ.get("TEST_DATABASE_URL")
PAGE_ID = "3" * 32
PAGE_URL = f"https://www.notion.so/{PAGE_ID}"
TASK_URL = "https://app.clickup.com/t/868j1zcc7"


def vector(axis):
    values = [0.0] * 2560
    values[axis] = 1.0
    return values


class Embedder:
    def __init__(self):
        self.calls = []

    def embed_text(self, *, text):
        self.calls.append(text)
        return json.dumps(vector(1 if "migration" in text.lower() else 0))


def chunk_file(tmp_path, collection, path, *, content, axis=0, chunk_id="shared-id"):
    rows = [{
        "collection": collection,
        "chunk_id": chunk_id,
        "manifest_path": "synthetic.json",
        "source_path": path,
        "source_name": "Synthetic guide",
        "chunk_index": 0,
        "token_count": 20,
        "header_path": ["Guide"],
        "header_text": "Guide",
        "content": content,
        "metadata": {"title": "Synthetic guide"},
        "embedding_model": "synthetic",
        "embedding": vector(axis),
    }]
    destination = tmp_path / f"{uuid.uuid4().hex}.json"
    destination.write_text(json.dumps(rows), encoding="utf-8")
    return destination


@pytest.fixture
def store(tmp_path, monkeypatch):
    if not DSN:
        pytest.skip("explicit TEST_DATABASE_URL required")
    monkeypatch.setenv("DATABASE_URL", DSN)
    suffix = uuid.uuid4().hex
    collections = {"notion": f"docs_notion_{suffix}", "clickup": f"docs_clickup_{suffix}"}

    def write(pipeline, path, content, *, axis=0, chunk_id="shared-id"):
        embedded = chunk_file(
            tmp_path, collections[pipeline], path, content=content,
            axis=axis, chunk_id=chunk_id,
        )
        return write_rows(
            embedded, DSN, table="docs", collection=collections[pipeline],
            source_path=path, source_pipeline=pipeline,
        )

    write("notion", PAGE_URL, "The onboarding checklist assigns a project owner.")
    write("clickup", TASK_URL, "The migration checklist requires a rollback plan.", axis=1)
    yield collections, write
    with psycopg.connect(DSN) as conn:
        conn.execute(
            "DELETE FROM internal_document_chunks WHERE collection = ANY(%s)",
            (list(collections.values()),),
        )


@pytest.fixture
def retriever(store):
    collections, _ = store
    built = HybridRetriever(
        dsn=DSN, table="docs", source_collections=collections,
        embedder=Embedder(), expand_queries=False,
    )
    yield built
    built.close()


def test_docs_is_an_internal_command_with_either_reference():
    assert parse_command("/DOCS\nonboarding checklist") == ("onboarding checklist", "docs")
    assert "docs" in LOCAL_SOURCES and "docs" not in PLANNER_SOURCES
    assert parse_local_request(f"{PAGE_URL} what changed", source="docs").task_id == PAGE_ID
    assert parse_local_request(f"{TASK_URL} what changed", source="docs").task_id == "868j1zcc7"
    assert where_for({"source": "docs"}) == "the Notion and ClickUp documentation"
    assert where_for({"source": "docs", "task_id": PAGE_ID}) == "this Notion page"
    with pytest.raises(LocalRequestError, match="One task or page"):
        parse_local_request(f"{TASK_URL} {PAGE_URL} what changed", source="docs")
    with pytest.raises(LocalRequestError, match="Ask something after /docs"):
        parse_local_request("", source="docs")


def test_docs_requires_explicit_distinct_collections():
    with pytest.raises(ValueError, match="explicit source_collections"):
        HybridRetriever(table="docs")
    with pytest.raises(ValueError, match="distinct"):
        HybridRetriever(table="docs", source_collections={"notion": "same", "clickup": "same"})


def test_global_ranking_keeps_colliding_chunk_ids_and_embeds_once(retriever):
    hits = retriever.retrieve("onboarding checklist", top_k=8)
    assert hits[0].source_pipeline == "notion"
    assert len(hits) == 2
    assert len({(hit.collection, hit.id) for hit in hits}) == 2
    assert {hit.id for hit in hits} == {"shared-id"}
    assert len(retriever.embedder.calls) == 1

    hits = retriever.retrieve("migration checklist", top_k=8)
    assert hits[0].source_pipeline == "clickup"
    assert hits[0].keyword_score > 0
    assert hits[0].semantic_score > 0.99


def test_both_searches_enforce_pipeline_collection_pairs_and_source_prefix(store, retriever):
    collections, write = store
    write("notion", f"{PAGE_URL}?file=appendix", "onboarding appendix", chunk_id="appendix")
    with psycopg.connect(DSN) as conn:
        # Simulate a misfiled historical row; separate IN filters would admit it.
        conn.execute(
            """INSERT INTO internal_document_chunks (
                collection, chunk_id, manifest_path, source_path, source_name,
                chunk_index, token_count, content, embedding_model, embedding, source_pipeline
            ) SELECT collection, 'wrong-pair', manifest_path, 'https://wrong.test', source_name,
                     chunk_index, token_count, content, embedding_model, embedding, 'clickup'
                FROM internal_document_chunks
               WHERE collection = %s AND chunk_id = 'shared-id'""",
            (collections["notion"],),
        )
    for rows in (
        retriever._semantic_search(json.dumps(vector(0))),
        retriever._keyword_search("onboarding"),
    ):
        assert rows
        assert all(row["chunk_id"] != "wrong-pair" for row in rows)
    narrowed = retriever.retrieve("onboarding", top_k=8, source_prefix=PAGE_URL)
    assert {hit.source for hit in narrowed} == {PAGE_URL, f"{PAGE_URL}?file=appendix"}


def test_replace_and_delete_cannot_modify_another_pipeline(store):
    collections, write = store
    write("notion", PAGE_URL, "The revised onboarding checklist.", chunk_id="replacement")
    assert delete_rows(
        DSN, table="docs", collection=collections["notion"],
        source_path=PAGE_URL, source_pipeline="clickup",
    ) == 0
    with psycopg.connect(DSN) as conn:
        rows = conn.execute(
            "SELECT chunk_id FROM internal_document_chunks WHERE collection = %s",
            (collections["notion"],),
        ).fetchall()
        assert rows == [("replacement",)]
    assert delete_rows(
        DSN, table="docs", collection=collections["notion"],
        source_path=PAGE_URL, source_pipeline="notion",
    ) == 1
    with psycopg.connect(DSN) as conn:
        assert conn.execute(
            "SELECT count(*) FROM internal_document_chunks WHERE collection = %s",
            (collections["clickup"],),
        ).fetchone()[0] == 1


def test_conflicting_chunk_ownership_rolls_back_replacement(store):
    collections, write = store
    other = "https://www.notion.so/" + "4" * 32
    write("notion", other, "Original other page", chunk_id="other-page")
    with pytest.raises(ValueError, match="already owned"):
        write("notion", other, "Must not overwrite the first page", chunk_id="shared-id")
    with psycopg.connect(DSN) as conn:
        row = conn.execute(
            "SELECT content FROM internal_document_chunks WHERE collection = %s AND source_path = %s",
            (collections["notion"], other),
        ).fetchone()
        assert row == ("Original other page",)


class NeverExternal:
    def __getattr__(self, name):
        raise AssertionError(f"/docs must not call the external path: {name}")


class Writer:
    def stream_answer(self, question, evidence, **kwargs):
        assert {item.source_pipeline for item in evidence} == {"notion", "clickup"}
        yield "Consult the onboarding guide [1] and migration guide [2]."


@pytest.mark.parametrize("stream", [True, False])
def test_api_graph_auth_and_persisted_citations(retriever, monkeypatch, stream):
    import api
    from auth import config, service
    from auth.passwords import Argon2Hasher
    from conversations.service import history_for_prompt
    from orchestration.graph import build_graph
    from tools.vault_search import VaultSearch

    monkeypatch.setattr(config, "ENFORCE", True)
    monkeypatch.setattr(config, "ALLOWED_EMAIL_DOMAINS", frozenset({"docs-test.example"}))
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    monkeypatch.setattr(config, "BOOTSTRAP_FIRST_USER_AS_ADMIN", False)
    service.set_service(service.AuthService(hasher=Argon2Hasher(time_cost=1, memory_kib=8192, parallelism=1)))
    graph = build_graph(
        claude_service=NeverExternal(),
        vault_search=VaultSearch(NeverExternal(), docs_retriever=retriever),
        external_search=NeverExternal(),
        generation_service=NeverExternal(),
        local_generation_service=Writer(),
    )
    monkeypatch.setattr(api, "compiled_graph", graph)
    email = f"docs-{uuid.uuid4().hex}@docs-test.example"
    client = TestClient(api.app)
    try:
        assert client.post("/api/ask", json={"question": "/docs checklist"}).status_code == 401
        credentials = {"email": email, "password": "CorrectHorse42x", "fullName": "Docs Tester"}
        assert client.post("/api/auth/signup", json=credentials).status_code == 201
        assert client.post("/api/auth/login", json=credentials).status_code == 200
        response = client.post(
            "/api/ask", json={"question": "/docs onboarding checklist", "stream": stream},
            headers={"X-CSRF-Token": client.cookies.get("vault_csrf") or ""},
        )
        assert response.status_code == 200
        if stream:
            from test_api_commands import events

            payloads = dict(events(response))
            assert "error" not in payloads, response.text
            sources = payloads["sources"]["sources"]
            conversation_id = payloads["conversation"]["conversation_id"]
        else:
            payload = response.json()
            sources = payload["sources"]
            conversation_id = payload["conversation_id"]
        assert {item["source_pipeline"] for item in sources} == {"notion", "clickup"}
        assert all(item["source"] == "internal" for item in sources)
        conversation = client.get(f"/api/conversations/{conversation_id}").json()["conversation"]
        assert conversation["messages"][-1]["sources"] == sources
        # Scoped to this account, as the answer path scopes it: a /docs turn
        # is a local source and never reaches the planner either way.
        user_id = client.get("/api/auth/me").json()["user"]["id"]
        assert history_for_prompt(conversation_id, user_id=user_id) == []
    finally:
        client.close()
        service.set_service(None)
        with psycopg.connect(DSN) as conn:
            conn.execute("DELETE FROM users WHERE email = %s", (email,))
            conn.execute("DELETE FROM auth_events WHERE email = %s", (email,))
            conn.execute("DELETE FROM auth_rate_limits")


def test_empty_scope_returns_the_docs_insufficient_evidence_answer():
    from orchestration.graph import build_graph
    from tools.vault_search import VaultSearch

    graph = build_graph(
        claude_service=NeverExternal(), vault_search=VaultSearch(NeverExternal()),
        external_search=NeverExternal(), generation_service=NeverExternal(),
        local_generation_service=Writer(),
    )
    result = asyncio.run(graph.ainvoke({"source": "docs", "question": "what is available"}))
    assert result["sources"] == []
    assert result["final_answer"] == "This isn't in the Notion and ClickUp documentation."
