"""The retrieval harness scores what it says it scores.

Pure functions only: no database, no Ollama. The harness itself is measured
against a real corpus; these pin the arithmetic and the split it reports on.
"""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

_PATH = Path(__file__).resolve().parent.parent / "bench" / "retrieval_eval.py"


@pytest.fixture(scope="module")
def harness():
    spec = importlib.util.spec_from_file_location("retrieval_eval", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def chunk(source):
    return SimpleNamespace(source=source)


class TestTheScore:
    def test_a_relevant_document_first_is_perfect(self, harness):
        s = harness.score(["a", "b", "c"], ["a"])
        assert s["recall@10"] == 1.0 and s["ndcg@10"] == 1.0 and s["mrr"] == 1.0
        assert s["hit@1"] == 1.0 and s["rank"] == 1

    def test_a_relevant_document_third_is_discounted(self, harness):
        s = harness.score(["x", "y", "a"], ["a"])
        assert s["mrr"] == pytest.approx(1 / 3)
        assert s["ndcg@10"] == pytest.approx(1 / math.log2(4))
        assert s["hit@1"] == 0.0 and s["hit@5"] == 1.0

    def test_a_relevant_document_outside_the_top_ten_is_a_miss(self, harness):
        documents = [f"d{i}" for i in range(10)] + ["a"]
        s = harness.score(documents, ["a"])
        assert s["recall@10"] == 0.0 and s["hit@10"] == 0.0 and s["ndcg@10"] == 0.0
        assert s["mrr"] == pytest.approx(1 / 11), "MRR still counts it beyond ten"

    def test_two_relevant_documents_share_the_recall(self, harness):
        assert harness.score(["a", "x"], ["a", "b"])["recall@10"] == 0.5


class TestTheRanking:
    def test_documents_are_counted_once_in_first_seen_order(self, harness):
        chunks = [chunk("a"), chunk("a"), chunk("b"), chunk("a"), chunk("c")]
        assert harness.ranked_documents(chunks) == ["a", "b", "c"]


class TestTheSplit:
    def test_an_id_always_lands_on_the_same_side(self, harness):
        assert all(harness.side("q-17") == harness.side("q-17") for _ in range(5))

    def test_the_split_is_roughly_seventy_thirty(self, harness):
        sides = [harness.side(f"q-{i}") for i in range(2000)]
        held_out = sides.count("held-out") / len(sides)
        assert 0.25 < held_out < 0.35


class TestTheGoldFile:
    def test_a_repeated_id_is_refused(self, harness, tmp_path):
        path = tmp_path / "gold.jsonl"
        line = json.dumps({"id": "a", "question": "q", "relevant": ["u"]})
        path.write_text(line + "\n" + line + "\n")
        with pytest.raises(ValueError):
            harness.load_gold(path)

    def test_a_question_with_no_relevant_document_is_unanswerable(self, harness, tmp_path):
        path = tmp_path / "gold.jsonl"
        path.write_text(json.dumps({"id": "u1", "question": "capital of France?"}) + "\n")
        assert harness.load_gold(path)[0]["answerable"] is False
