"""The retriever, which had no tests at all.

Both halves are Postgres: pgvector cosine over halfvec for the dense side,
`websearch_to_tsquery` with `ts_rank_cd` for the keyword side, blended with
weighted RRF. No BM25 and no reranker, whatever older notes say.

The embedder is faked, so these run without Ollama and without measuring it.
What is exercised is the part that is this project's own: the SQL, the fusion,
the shape of the answer, and what happens when the question is not a question.
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)
DIMENSIONS = 2560


def database_is_up() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.document_chunks')")
            return cur.fetchone()[0] is not None
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not database_is_up(), reason="no PostgreSQL with document_chunks at TEST_DATABASE_URL"
)


class FakeEmbedder:
    """Returns a fixed vector. The retriever's job is what it does with the
    rows that come back, not what the embedding model thinks."""

    def __init__(self):
        self.calls: list[str] = []

    def embed_text(self, *, text: str) -> str:
        self.calls.append(text)
        return "[" + ",".join(["0.01"] * DIMENSIONS) + "]"


@pytest.fixture
def collection():
    name = f"retrieval_test_{uuid.uuid4().hex[:10]}"
    yield name
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM document_chunks WHERE collection = %s", (name,))
        conn.commit()


def add_chunk(collection: str, *, path: str, content: str, name: str = "A page"):
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO document_chunks
                (collection, chunk_id, manifest_path, source_path, source_name,
                 chunk_index, token_count, content, embedding_model, embedding)
            VALUES (%s, %s, 'm.json', %s, %s, 0, 5, %s, 'fake',
                    array_fill(0.01::real, ARRAY[%s])::halfvec)
            """,
            (collection, uuid.uuid4().hex, path, name, content, DIMENSIONS),
        )
        conn.commit()


@pytest.fixture
def retriever(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DSN)
    from retrieve.hybrid_retriever import HybridRetriever

    built = HybridRetriever(
        embedder=FakeEmbedder(), dsn=DSN, expand_queries=False
    )
    yield built
    built.close()


class TestTheAnswerShape:
    def test_it_finds_a_chunk_by_its_words(self, retriever, collection):
        add_chunk(
            collection,
            path="https://x.test/a",
            content="Zarquon frobnication is configured under settings.",
        )

        hits = retriever.retrieve("zarquon frobnication", top_k=5)

        assert any("Zarquon" in h.text for h in hits)

    def test_scores_come_back_in_order(self, retriever, collection):
        for n in range(5):
            add_chunk(collection, path=f"https://x.test/{n}", content=f"widget {n}")

        hits = retriever.retrieve("widget", top_k=5)

        assert [h.score for h in hits] == sorted(
            (h.score for h in hits), reverse=True
        )

    def test_no_chunk_appears_twice(self, retriever, collection):
        """A chunk found by both halves is one result, not two. Duplicates
        would spend the answer's context budget saying the same thing."""
        add_chunk(
            collection, path="https://x.test/dup", content="quibbling snorkelwhacker"
        )

        hits = retriever.retrieve("quibbling snorkelwhacker", top_k=10)

        assert len({h.id for h in hits}) == len(hits)


class TestQueriesNobodyWouldType:
    """None of these should reach a person as a stack trace."""

    @pytest.mark.parametrize(
        "label,query",
        [
            ("empty", ""),
            ("whitespace", "  \n\t "),
            ("punctuation", "!!! ??? ***"),
            ("tsquery operators", "workflow & | ! <-> :* ()"),
            ("unbalanced quote", 'workflow "unclosed'),
            ("injection shaped", "'; DROP TABLE document_chunks; --"),
            ("like wildcards", "100% _wildcard_"),
            ("emoji", "🎉🚀"),
            ("non-latin", "كيف أنشئ سير عمل"),
            ("only stopwords", "the a an of and to"),
            ("very long", "workflow " * 2000),
        ],
    )
    def test_it_answers_rather_than_raising(self, retriever, label, query):
        assert isinstance(retriever.retrieve(query, top_k=3), list)

    def test_a_nul_byte_does_not_reach_postgres(self, retriever):
        """A question arrives as JSON and JSON permits \\u0000, so a client can
        send one without trying. It survived the route's `.strip()`, reached
        the keyword search and psycopg raised DataError, which is a 500 for
        anyone signed in."""
        assert isinstance(retriever.retrieve("workflow \x00 help", top_k=3), list)

    def test_the_table_is_still_there_afterwards(self, retriever, collection):
        add_chunk(collection, path="https://x.test/a", content="still here")
        retriever.retrieve("'; DROP TABLE document_chunks; --", top_k=3)

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM document_chunks WHERE collection = %s",
                (collection,),
            )
            assert cur.fetchone()[0] == 1


class TestTopK:
    def test_zero_asks_for_nothing(self, retriever, collection):
        add_chunk(collection, path="https://x.test/a", content="something")
        assert retriever.retrieve("something", top_k=0) == []

    def test_a_negative_count_is_not_a_slice_from_the_end(
        self, retriever, collection
    ):
        """`fused[:-5]` is everything but the last five, so a negative top_k
        used to return a long list instead of none."""
        for n in range(8):
            add_chunk(collection, path=f"https://x.test/{n}", content=f"thing {n}")

        assert retriever.retrieve("thing", top_k=-5) == []

    def test_asking_for_more_than_exists_gives_what_there_is(
        self, retriever, collection
    ):
        add_chunk(collection, path="https://x.test/a", content="lonely chunk here")

        hits = retriever.retrieve("lonely chunk here", top_k=10_000)

        assert 0 < len(hits) <= retriever.candidate_pool


class TestScoping:
    def test_a_source_prefix_narrows_to_one_document(self, retriever, collection):
        add_chunk(collection, path="https://x.test/wanted", content="shared phrase")
        add_chunk(collection, path="https://x.test/other", content="shared phrase")

        hits = retriever.retrieve(
            "shared phrase", top_k=10, source_prefix="https://x.test/wanted"
        )

        assert hits
        assert {h.source for h in hits} == {"https://x.test/wanted"}

    def test_the_prefix_also_matches_a_document_attachment(
        self, retriever, collection
    ):
        """One task's description is the URL itself; its attachments add
        `?attachment=<id>`, and both belong to that task."""
        add_chunk(collection, path="https://x.test/t/1", content="peculiar marker")
        add_chunk(
            collection,
            path="https://x.test/t/1?attachment=9",
            content="peculiar marker",
        )
        add_chunk(collection, path="https://x.test/t/10", content="peculiar marker")

        hits = retriever.retrieve(
            "peculiar marker", top_k=10, source_prefix="https://x.test/t/1"
        )

        sources = {h.source for h in hits}
        assert "https://x.test/t/1" in sources
        assert "https://x.test/t/1?attachment=9" in sources
        # Not the neighbouring task whose id merely starts the same way.
        assert "https://x.test/t/10" not in sources


class TestTableSelection:
    """ClickUp material lives in its own table, which is what keeps it out of a
    plain question's retrieval (ADR-004)."""

    def test_the_known_tables_are_accepted(self, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", DSN)
        from retrieve.hybrid_retriever import TABLES, HybridRetriever

        for table in TABLES:
            scope = {"notion": "notion_internal", "clickup": "clickup_internal"} if table == "docs" else None
            built = HybridRetriever(
                embedder=FakeEmbedder(), dsn=DSN, table=table, source_collections=scope,
            )
            built.close()

    def test_anything_else_is_refused_rather_than_interpolated(self):
        from retrieve.hybrid_retriever import HybridRetriever

        with pytest.raises(ValueError):
            HybridRetriever(
                embedder=FakeEmbedder(),
                dsn=DSN,
                table="document_chunks; DROP TABLE users; --",
            )


class TestTheConfidenceSignal:
    """`score` is reciprocal rank fusion, which is arithmetic on positions.
    The top three of every query come back around 0.0131, 0.0129, 0.0127
    whether the passage answers the question or has nothing to do with it, so
    nothing downstream can tell "found it" from "found the nearest thing in a
    corpus that does not contain it". FR-9 needs that distinction to route
    between an answer, the fallback and an honest not-found.
    """

    @staticmethod
    def _row(chunk_id: str, semantic: float = 0.0, keyword: float = 0.0) -> dict:
        return {
            "chunk_id": chunk_id, "collection": "c", "source_path": f"u/{chunk_id}",
            "source_name": "A page", "header_path": [], "header_text": "",
            "content": "text", "metadata": {}, "chunk_index": 0,
            "semantic_score": semantic, "keyword_score": keyword,
        }

    def test_the_fusion_carries_the_similarity_through(self, retriever):
        """On the fusion directly rather than through a search: the test chunks
        here all share one embedding, and against a real corpus behind an HNSW
        index, which is approximate, whether the dense half returns one of them
        depends on what the previous test inserted. That made this pass alone
        and fail beside its neighbours, which is a property of the fixture and
        not of the code under test."""
        fused = retriever._reciprocal_rank_fusion(
            [self._row("a", semantic=0.83)], [self._row("a", keyword=0.4)]
        )

        assert fused[0]["semantic_score"] == pytest.approx(0.83)
        assert fused[0]["keyword_score"] == pytest.approx(0.4)

    def test_a_chunk_found_by_the_keyword_half_alone_has_no_similarity(
        self, retriever
    ):
        """Zero rather than absent, so a caller reading it always gets a number
        and a passage no semantic search reached cannot look confident."""
        fused = retriever._reciprocal_rank_fusion([], [self._row("b", keyword=0.4)])

        assert fused[0]["semantic_score"] == 0.0

    def test_the_fused_score_says_nothing_about_relevance(self, retriever):
        """The reason the other field exists. Two passages found at the same
        positions get the same fused score whether one is an answer and the
        other has nothing to do with the question: on the real corpus a good
        question and "what is the capital of France" both come back at 0.0131,
        while the similarity reads 0.71 against 0.29."""
        answer = retriever._reciprocal_rank_fusion(
            [self._row("good", semantic=0.71)], []
        )
        nonsense = retriever._reciprocal_rank_fusion(
            [self._row("bad", semantic=0.29)], []
        )

        assert answer[0]["fusion_score"] == nonsense[0]["fusion_score"]
        assert answer[0]["semantic_score"] > nonsense[0]["semantic_score"]


class TestSpreadingAcrossDocuments:
    def test_one_document_does_not_take_every_slot(self, retriever, collection):
        """An answer's context budget is the scarce thing, and spending it on
        one article four times buys nothing when the next article is relevant.

        Enough other documents to fill the room, because the cap is a
        preference and not a promise: the test below covers what happens when
        there is nothing else to put there.
        """
        for n in range(6):
            add_chunk(
                collection,
                path="https://x.test/hoggish",
                content=f"snorkelwhacker calibration part {n}",
                name="Hoggish",
            )
        for n in range(4):
            add_chunk(
                collection,
                path=f"https://x.test/other-{n}",
                content=f"snorkelwhacker calibration elsewhere {n}",
                name=f"Other {n}",
            )

        hits = retriever.retrieve("snorkelwhacker calibration", top_k=4)

        assert sum(1 for h in hits if h.source == "https://x.test/hoggish") <= 2
        assert len({h.source for h in hits}) >= 3

    def test_it_still_returns_as_many_as_asked_for(self, retriever, collection):
        """Deferred, not discarded: when nothing else can fill the room, the
        capped document's later passages come back rather than a short list."""
        for n in range(5):
            add_chunk(
                collection,
                path="https://x.test/only",
                content=f"quibbling frobnication {n}",
            )

        hits = retriever.retrieve("quibbling frobnication", top_k=4)

        assert len(hits) == 4

    def test_naming_a_source_turns_the_cap_off(self, retriever, collection):
        """`/attachment` and `/clickup` narrow to one document deliberately, so
        every passage being from it is the point rather than a problem."""
        for n in range(5):
            add_chunk(
                collection,
                path="https://x.test/one",
                content=f"peculiar widget {n}",
            )

        hits = retriever.retrieve(
            "peculiar widget", top_k=4, source_prefix="https://x.test/one"
        )

        assert len(hits) == 4
        assert {h.source for h in hits} == {"https://x.test/one"}

    def test_the_cap_can_be_turned_off(self, monkeypatch, collection):
        monkeypatch.setenv("DATABASE_URL", DSN)
        from retrieve.hybrid_retriever import HybridRetriever

        for n in range(5):
            add_chunk(collection, path="https://x.test/all", content=f"lopsided {n}")

        built = HybridRetriever(
            embedder=FakeEmbedder(), dsn=DSN, expand_queries=False,
            max_per_document=0,
        )
        try:
            hits = built.retrieve("lopsided", top_k=4)
            assert len(hits) == 4
        finally:
            built.close()


class TestTheCandidatePoolIsConnected:
    def test_widening_it_widens_what_comes_back(self, monkeypatch, collection):
        """It only trimmed the fused list before, so both searches still asked
        for thirty rows however it was set: a knob that moved nothing."""
        monkeypatch.setenv("DATABASE_URL", DSN)
        from retrieve.hybrid_retriever import HybridRetriever

        for n in range(45):
            add_chunk(collection, path=f"https://x.test/{n}", content=f"gribble {n}")

        narrow = HybridRetriever(
            embedder=FakeEmbedder(), dsn=DSN, expand_queries=False,
            candidate_pool=10, max_per_document=0,
        )
        wide = HybridRetriever(
            embedder=FakeEmbedder(), dsn=DSN, expand_queries=False,
            candidate_pool=40, max_per_document=0,
        )
        try:
            assert len(narrow.retrieve("gribble", top_k=100)) == 10
            assert len(wide.retrieve("gribble", top_k=100)) > 10
        finally:
            narrow.close()
            wide.close()


class TestExpansionFailingIsVisible:
    """Expansion is what carries the keyword half across a paraphrase: without
    it that half finds under half of what it should on reworded questions. It
    returned the question unchanged on every failure and said nothing, so a
    missing CLI degraded retrieval indefinitely with no way to notice."""

    def test_a_missing_cli_is_reported(self, monkeypatch, caplog):
        monkeypatch.setenv("DATABASE_URL", DSN)
        from retrieve.hybrid_retriever import HybridRetriever

        built = HybridRetriever(embedder=FakeEmbedder(), dsn=DSN)
        try:
            def missing(*a, **k):
                raise FileNotFoundError("claude")

            monkeypatch.setattr(
                "retrieve.hybrid_retriever.subprocess.run", missing
            )
            with caplog.at_level("WARNING"):
                assert built._expand_query("a question") == "a question"
            assert "not on PATH" in caplog.text
        finally:
            built.close()

    def test_a_nonzero_exit_is_reported(self, monkeypatch, caplog):
        monkeypatch.setenv("DATABASE_URL", DSN)
        from retrieve.hybrid_retriever import HybridRetriever

        built = HybridRetriever(embedder=FakeEmbedder(), dsn=DSN)
        try:
            class Failed:
                returncode = 1
                stdout = ""
                stderr = "model unavailable"

            monkeypatch.setattr(
                "retrieve.hybrid_retriever.subprocess.run", lambda *a, **k: Failed()
            )
            with caplog.at_level("WARNING"):
                assert built._expand_query("a question") == "a question"
            assert "model unavailable" in caplog.text
        finally:
            built.close()


class TestTheConfidenceFloor:
    """Below the floor a passage is the nearest thing in the corpus rather than
    an answer, and handing it to the writer invites a confident reply built on
    nothing. Asked "what is the capital of France" the corpus returned HubL
    postal-code documentation, and the writer had nothing to tell it that was
    wrong.

    Calibrated 2026-09-09 against hubspot_docs: 160 questions the corpus
    answers scored 0.555 at the lowest, 12 it cannot answer scored 0.433 at the
    highest, and 0.5 sits in the middle of that gap. Off by default here,
    because the value has only been calibrated for one collection.
    """

    def _floored(self, dsn: str, floor: float):
        from retrieve.hybrid_retriever import HybridRetriever

        return HybridRetriever(
            embedder=FakeEmbedder(), dsn=dsn, expand_queries=False,
            min_semantic_score=floor,
        )

    def test_a_passage_below_the_floor_is_dropped(self, monkeypatch, collection):
        monkeypatch.setenv("DATABASE_URL", DSN)
        add_chunk(collection, path="https://x.test/a", content="grommet calibration")

        # Above every cosine any chunk can reach, so everything is "too far".
        built = self._floored(DSN, 1.01)
        try:
            assert built.retrieve("grommet calibration", top_k=5) == []
        finally:
            built.close()

    def test_the_same_question_answers_with_the_floor_off(
        self, monkeypatch, collection
    ):
        """The other half of the test above: it is the floor doing that, not
        an empty corpus or a broken query."""
        monkeypatch.setenv("DATABASE_URL", DSN)
        add_chunk(collection, path="https://x.test/a", content="grommet calibration")

        built = self._floored(DSN, 0.0)
        try:
            assert built.retrieve("grommet calibration", top_k=5)
        finally:
            built.close()

    def test_naming_a_source_turns_the_floor_off(self, monkeypatch, collection):
        """`/attachment` and `/clickup` narrow to one document deliberately.
        "Summarise this task" is a fair question whose passages need not
        resemble it at all, and abstaining there would be wrong."""
        monkeypatch.setenv("DATABASE_URL", DSN)
        add_chunk(collection, path="https://x.test/named", content="peculiar widget")

        built = self._floored(DSN, 1.01)
        try:
            hits = built.retrieve(
                "summarise this", top_k=5, source_prefix="https://x.test/named"
            )
            assert hits
        finally:
            built.close()

    def test_the_default_is_off(self, retriever):
        """Calibrated for hubspot_docs only. internal_document_chunks and task_comments
        are different text, so the two retrievers built for them leave it
        alone and api.py turns it on for the corpus alone."""
        assert retriever.min_semantic_score == 0.0

    def test_the_calibrated_value_is_between_the_two_distributions(self):
        from retrieve.hybrid_retriever import MIN_SEMANTIC_SCORE

        # 0.433 was the highest scoring question the corpus cannot answer,
        # 0.555 the lowest it can. Anything outside that gap is either
        # answering nonsense or refusing real questions.
        assert 0.433 < MIN_SEMANTIC_SCORE < 0.555


class TestTheConnectionDoesNotHoldATransaction:
    """The retriever's connection lives for the life of the process.

    psycopg defaults to `autocommit=False`, and there is no commit or rollback
    anywhere in hybrid_retriever.py, so the first query opened a transaction
    that never ended. Two things followed, and the second is the one that took
    retrieval down: a statement that fails puts the transaction in the aborted
    state, and every query afterwards answers "current transaction is aborted"
    until somebody restarts the process.
    """

    def test_it_is_idle_between_queries(self, retriever, collection):
        add_chunk(collection, path="https://x.test/idle", content="Anything at all.")

        retriever.retrieve("anything", top_k=1)

        assert retriever._conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE

    def test_a_failed_statement_does_not_break_the_next_one(
        self, retriever, collection
    ):
        add_chunk(
            collection,
            path="https://x.test/after",
            content="Zarquon frobnication is configured under settings.",
        )

        # Something goes wrong on the shared connection: a statement timeout, a
        # cancelled query, a migration mid-flight. Any of them leaves the same
        # mark.
        with pytest.raises(psycopg.errors.UndefinedTable):
            with retriever._conn.cursor() as cur:
                cur.execute("SELECT * FROM a_table_that_is_not_there")

        hits = retriever.retrieve("zarquon frobnication", top_k=5)

        assert any("Zarquon" in hit.text for hit in hits)
