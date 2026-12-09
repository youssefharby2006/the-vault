"""Measure retrieval on a gold question set, apart from answer quality.

PRD section 13 and constraint 10: retrieval is evaluated on its own, and the
numbers that decide anything come from a sealed held-out set that was never
used for tuning. This file is that harness.

**The gold set.** One JSON object per line:

    {"id": "...", "question": "...", "relevant": ["<article url>", ...],
     "answerable": true, "slice": "kb" | "developers" | "unanswerable",
     "style": "..."}

Relevance is judged per document, by its URL, because a consultant is served by
the right article, not by one particular chunk of it. `relevant` lists every
article that answers the question. An `answerable: false` question has none,
and the retriever is right to return nothing for it.

**The split.** Each question's id is hashed to a permanent side: about 70% dev,
30% held-out. The same id always lands on the same side, so adding questions
never moves an old one across. Tune on dev. The held-out side runs only with
`--final`, and the report says so in its first line, because a held-out number
somebody tuned against is a dev number with a misleading name.

**The metrics**, on the documents in rank order (the chunks' URLs, first
occurrence kept):

    recall@10   share of the relevant documents in the top ten
    nDCG@10     binary relevance, log2 discount
    MRR         1 / rank of the first relevant document, 0 if none in the pool
    hit@k       whether any relevant document is in the top k
    abstained   share of unanswerable questions that got no results at all

Targets (CLAUDE.md): recall@10 >= 0.85, nDCG@10 >= 0.70, MRR reported.

**The configurations** are the product's retriever with one thing changed, so
each row isolates one decision:

    fusion       the product's weights and floor (0.8 dense, 0.2 keyword,
                 floor 0.5) with query expansion off
    dense        the keyword half off
    keyword      the dense half off, and the floor off (it keeps only what
                 the dense half found)
    no-floor     fusion without the 0.5 semantic floor
    no-cap       fusion without the two-passages-per-document cap
    expansion    fusion with Claude query expansion: what a plain question
                 actually gets, since HybridRetriever expands by default.
                 Only with --expand, because it sends every question to the
                 Claude CLI

Each question's embedding is computed once and shared by every configuration,
so the comparison costs one Ollama call per question, not one per row.

**What these numbers are and are not.** Measured on whatever machine runs this.
The latency column does not transfer to the Mac mini. A model-written gold set
is not a consultant's: until consultants write questions (PRD, Week 3), treat
the result as a floor on how bad things can be, not a claim of how good.

Usage (inside the backend container, which has the database and Ollama):

    python bench/retrieval_eval.py gold.jsonl                  # dev side
    python bench/retrieval_eval.py gold.jsonl --configs fusion,dense
    python bench/retrieval_eval.py gold.jsonl --expand         # adds expansion
    python bench/retrieval_eval.py gold.jsonl --final          # held-out, once
    python bench/retrieval_eval.py gold.jsonl --out report.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from retrieve.hybrid_retriever import (  # noqa: E402
    MIN_SEMANTIC_SCORE,
    HybridRetriever,
)

TOP_K = 10
HELD_OUT_SHARE = 0.30

CONFIGS: dict[str, dict] = {
    "fusion": {},
    "dense": {"sparse_weight": 0.0},
    # The floor off as well: it drops every passage the dense half did not
    # find (semantic score 0), so with it on, "keyword only" was keyword
    # results filtered by the dense half, and scored like dense.
    "keyword": {"dense_weight": 0.0, "min_semantic_score": 0.0},
    "no-floor": {"min_semantic_score": 0.0},
    "no-cap": {"max_per_document": 10_000},
    "expansion": {"expand_queries": True},
}

# What every configuration starts from: the product's corpus retriever as
# api.py builds it, with expansion off so the default run sends nothing out.
BASE = {
    # document_chunks: the HubSpot articles and the saved web pages together,
    # which is what a plain question searches.
    "table": "documents",
    "expand_queries": False,
    "min_semantic_score": MIN_SEMANTIC_SCORE,
}


def side(question_id: str) -> str:
    """The permanent split for one question: "dev" or "held-out"."""
    digest = hashlib.sha256(question_id.encode("utf-8")).digest()
    return "held-out" if digest[0] / 256 < HELD_OUT_SHARE else "dev"


def load_gold(path: Path) -> list[dict]:
    questions = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        item = json.loads(line)
        if not item.get("id") or not item.get("question"):
            raise ValueError(f"{path}:{number}: every question needs an id and a question")
        item.setdefault("relevant", [])
        item.setdefault("answerable", bool(item["relevant"]))
        item.setdefault("slice", "kb")
        questions.append(item)
    ids = [q["id"] for q in questions]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path}: question ids repeat")
    return questions


def ranked_documents(chunks) -> list[str]:
    """Document URLs in rank order, each once."""
    seen: dict[str, None] = {}
    for chunk in chunks:
        seen.setdefault(chunk.source, None)
    return list(seen)


def score(documents: list[str], relevant: list[str]) -> dict:
    wanted = set(relevant)
    top = documents[:TOP_K]
    gains = [1.0 if doc in wanted else 0.0 for doc in top]
    dcg = sum(g / math.log2(i + 2) for i, g in enumerate(gains))
    ideal = sum(1.0 / math.log2(i + 2) for i in range(min(len(wanted), TOP_K)))
    first = next((i + 1 for i, doc in enumerate(documents) if doc in wanted), None)
    return {
        "recall@10": len(wanted & set(top)) / len(wanted),
        "ndcg@10": dcg / ideal if ideal else 0.0,
        "mrr": 1.0 / first if first else 0.0,
        "hit@1": float(bool(wanted & set(documents[:1]))),
        "hit@5": float(bool(wanted & set(documents[:5]))),
        "hit@10": float(bool(wanted & set(top))),
        "rank": first,
    }


def _cached_embeddings(retriever: HybridRetriever, cache: dict) -> None:
    """Share one embedding per question across every configuration."""
    embed = retriever._embed_query

    def cached(query: str):
        if query not in cache:
            cache[query] = embed(query)
        return cache[query]

    retriever._embed_query = cached


def embed_all(questions: list[dict]) -> tuple[dict, list[float]]:
    """Every question's embedding, computed once up front and timed apart.

    Timed inside the first configuration instead, it made that row look slow
    and every later row, reading the cache, look free.
    """
    cache: dict = {}
    timings: list[float] = []
    retriever = HybridRetriever(**BASE)
    try:
        for question in questions:
            query = question["question"]
            started = time.perf_counter()
            cache[query] = retriever._embed_query(query)
            timings.append(time.perf_counter() - started)
    finally:
        retriever.close()
    return cache, timings


def run(questions: list[dict], configs: list[str], cache: dict | None = None) -> dict:
    cache = {} if cache is None else cache
    report: dict = {}
    for name in configs:
        retriever = HybridRetriever(**{**BASE, **CONFIGS[name]})
        _cached_embeddings(retriever, cache)
        rows = []
        try:
            for question in questions:
                started = time.perf_counter()
                chunks = retriever.retrieve(question["question"], top_k=TOP_K)
                elapsed = time.perf_counter() - started
                documents = ranked_documents(chunks)
                row = {
                    "id": question["id"],
                    "slice": question["slice"],
                    "answerable": question["answerable"],
                    "latency_s": round(elapsed, 3),
                    "documents": documents[:TOP_K],
                    "top_semantic": round(max((c.semantic_score for c in chunks), default=0.0), 3),
                }
                if question["answerable"]:
                    row.update(score(documents, question["relevant"]))
                else:
                    row["abstained"] = not chunks
                rows.append(row)
        finally:
            retriever.close()
        report[name] = {"summary": summarise(rows), "rows": rows}
        print(f"  {name}: done ({len(rows)} questions)", file=sys.stderr)
    return report


def _mean(rows: list[dict], key: str) -> float | None:
    values = [r[key] for r in rows if key in r]
    return round(statistics.fmean(values), 3) if values else None


def summarise(rows: list[dict]) -> dict:
    answerable = [r for r in rows if r["answerable"]]
    unanswerable = [r for r in rows if not r["answerable"]]
    latencies = sorted(r["latency_s"] for r in rows)
    summary = {
        "answerable": len(answerable),
        "unanswerable": len(unanswerable),
        **{k: _mean(answerable, k) for k in ("recall@10", "ndcg@10", "mrr", "hit@1", "hit@5", "hit@10")},
        "abstained": _mean(unanswerable, "abstained"),
        "latency_p50_s": latencies[len(latencies) // 2] if latencies else None,
        "latency_p95_s": latencies[int(len(latencies) * 0.95)] if latencies else None,
        "by_slice": {},
    }
    for name in sorted({r["slice"] for r in answerable}):
        part = [r for r in answerable if r["slice"] == name]
        summary["by_slice"][name] = {
            "n": len(part),
            **{k: _mean(part, k) for k in ("recall@10", "ndcg@10", "mrr", "hit@1")},
        }
    return summary


def table(report: dict, heading: str) -> str:
    lines = [
        heading,
        "",
        "| config | n | recall@10 | nDCG@10 | MRR | hit@1 | hit@5 | abstained | p50 s | p95 s |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, result in report.items():
        s = result["summary"]
        lines.append(
            f"| {name} | {s['answerable']}+{s['unanswerable']} | {s['recall@10']} | {s['ndcg@10']} "
            f"| {s['mrr']} | {s['hit@1']} | {s['hit@5']} | {s['abstained']} "
            f"| {s['latency_p50_s']} | {s['latency_p95_s']} |"
        )
    lines += ["", "Targets: recall@10 >= 0.85, nDCG@10 >= 0.70. Slices (recall@10 / nDCG@10):"]
    for name, result in report.items():
        parts = ", ".join(
            f"{k} n={v['n']} {v['recall@10']}/{v['ndcg@10']}"
            for k, v in result["summary"]["by_slice"].items()
        )
        lines.append(f"- {name}: {parts}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("gold", type=Path)
    parser.add_argument("--configs", default="fusion,dense,keyword,no-floor,no-cap")
    parser.add_argument("--expand", action="store_true", help="add the expansion row (sends questions to the Claude CLI)")
    parser.add_argument("--final", action="store_true", help="run the sealed held-out side instead of dev")
    parser.add_argument("--out", type=Path, help="write the full report as JSON")
    args = parser.parse_args()

    configs = [c for c in args.configs.split(",") if c]
    if args.expand and "expansion" not in configs:
        configs.append("expansion")
    unknown = [c for c in configs if c not in CONFIGS]
    if unknown:
        parser.error(f"unknown configs: {unknown}; choose from {sorted(CONFIGS)}")

    wanted = "held-out" if args.final else "dev"
    questions = [q for q in load_gold(args.gold) if side(q["id"]) == wanted]
    heading = (
        f"# Retrieval, {wanted} side: {len(questions)} questions"
        + ("  (FINAL: the sealed held-out set; do not tune on this)" if args.final else "")
    )
    print(heading, file=sys.stderr)

    cache, timings = embed_all(questions)
    ordered = sorted(timings)
    embedding = {
        "p50_s": round(ordered[len(ordered) // 2], 3) if ordered else None,
        "p95_s": round(ordered[int(len(ordered) * 0.95)], 3) if ordered else None,
    }
    report = run(questions, configs, cache)
    print(table(report, heading))
    print(
        f"\nQuery embedding, once per question and not in the latency columns: "
        f"p50 {embedding['p50_s']} s, p95 {embedding['p95_s']} s."
    )
    if args.out:
        args.out.write_text(json.dumps(
            {"side": wanted, "embedding": embedding, "report": report}, indent=1, ensure_ascii=False
        ))


if __name__ == "__main__":
    main()
