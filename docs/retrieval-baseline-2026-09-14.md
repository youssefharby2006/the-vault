# Retrieval baseline, 2026-09-14

First measurement of the corpus retriever (`retrieve/hybrid_retriever.py`) against the PRD's retrieval targets. It was measured apart from answer quality (PRD section 13), with `backend/bench/retrieval_eval.py` on `backend/bench/data/retrieval_gold_v1.jsonl`.

## What was measured

**The gold set (v1)**
- 340 questions: 300 answerable, 40 the corpus cannot answer.
- Written in a consultant's words from a seeded (20260914), stratified random sample of 300 articles. That is 256 knowledge base and 44 developer articles, in proportion to the corpus: 1,858 and 313 of 2,171.
- No question reuses its article's title.
- Relevance is judged per article. Ten articles that are byte-identical copies at another URL count as relevant too.
- The 40 unanswerable questions: 15 about other products, 10 business or legal, 10 about specific clients, 5 off-topic.

**The split**
- Every question's id hashes to a permanent side.
- **Dev** has 248 questions (217 answerable, 31 unanswerable). All numbers below are dev.
- **Held-out** has 92 questions. It is sealed, runs only with `--final`, and nothing was tuned on it.

**Where**
- The backend container on the Intel Mac (CPU Ollama, `qwen3-embedding:4b`).
- The corpus is `document_chunks`: 2,171 HubSpot articles and 397 saved web pages, 19,591 chunks.

## Results (dev, 217 answerable and 31 unanswerable)

| Configuration | recall@10 | nDCG@10 | MRR | hit@1 | hit@5 | abstained |
|---|---|---|---|---|---|---|
| Fusion: 0.8 dense, 0.2 keyword, floor 0.5, no expansion | **0.917** | **0.806** | 0.768 | 0.673 | 0.903 | 0.387 |
| Fusion with query expansion (what the product runs) | 0.917 | 0.810 | 0.773 | 0.677 | 0.899 | 0.387 |
| Dense only | 0.916 | 0.807 | 0.770 | 0.677 | 0.894 | 0.387 |
| Keyword only (floor off) | 0.912 | 0.790 | 0.748 | 0.645 | 0.889 | 0.000 |
| Fusion, no floor | 0.917 | 0.806 | 0.768 | 0.673 | 0.903 | 0.000 |
| Fusion, no per-document cap | 0.908 | 0.802 | 0.766 | 0.673 | 0.899 | 0.387 |

- **Targets:** recall@10 ≥ 0.85 and nDCG@10 ≥ 0.70. Both pass on dev.
- **By article type (fusion):** knowledge base 0.922 / 0.807 (n=179), developer 0.895 / 0.801 (n=38).
- **By question style (fusion):**

  | Style | n | recall@10 | nDCG@10 | hit@1 |
  |---|---|---|---|---|
  | vague | 52 | 0.923 | 0.849 | 0.769 |
  | troubleshooting | 43 | 0.930 | 0.837 | 0.721 |
  | how-to | 83 | 0.928 | 0.757 | 0.554 |
  | client context | 39 | 0.872 | 0.819 | 0.744 |

- **Latency on this machine:**
  - The search itself takes a median of 5 to 12 ms.
  - Embedding the question takes a median of 0.56 s (p95 0.83 s), so it is nearly all of retrieval's time.
  - Neither number transfers to the Mac mini.

## What the numbers say

1. **Retrieval clears the targets on this set, with little margin for the hard styles.**
   - Client-context questions ("my client wants their reps to...") are the hardest to find at all: 0.872.
   - How-to questions usually find the right article but rank it first only 55% of the time.
2. **The 18 misses are of two kinds.**
   - **A sibling article that arguably also answers.** The dedupe question retrieved "deduplication-of-records", and the API-key question retrieved the personal-access-key page. With one article labelled per question these count as misses, so true recall is somewhat higher.
   - **Real vocabulary gaps.** The question describes a goal and the article names the feature: "only show engineering roles when Department is Engineering" should find conditional property options, and "force a property to accept numbers only" should find validation rules. A reranker or query expansion exists to fix exactly this.
3. **Dense, keyword and fusion score almost the same here.** The 9 September measurement had keyword alone falling to 0.48 hit@10 on reworded headlines. These questions were written by a model reading the article, so they share its vocabulary more than a consultant's would. That flatters the keyword half, and it is the main reason not to read these numbers as a claim about real traffic.
4. **The per-document cap costs nothing and helps a little.** Removing it lowers recall from 0.917 to 0.908.
5. **Query expansion adds no measurable accuracy on this set, and takes about 9 seconds.**
   - Every plain question is expanded by default: `HybridRetriever(expand_queries=True)` rewrites it through the Claude CLI.
   - With and without expansion, not one question changed outcome: no article entered or left the top ten. The right article moved up on 8 questions and down on 4 (MRR 0.773 against 0.768).
   - The cost is retrieval time of a median 9.2 s and a p95 of 14.3 s, against 12 ms and 71 ms without it. That is most of the 15-second answer budget, spent before generation starts, and it sends every question to a cloud model in the internal path (NFR-1).
   - **The caveat is large.** These questions share their article's vocabulary, which is exactly where expansion helps least; the 9 September measurement saw the keyword half fall from 0.983 to 0.483 hit@10 once headlines were reworded.
   - **Ruled 2026-09-14: expansion stays on.** See "Decisions" below.
6. **The 0.5 score floor stops nonsense, not plausible off-topic questions.**
   - It kept every answerable question and refused only 12 of 31 unanswerable ones.
   - Questions about neighbouring tools and topics score like real ones: a Pipedrive automation 0.763, retainer pricing 0.717, the UAE VAT rate 0.700. The median answerable question scores 0.745.
   - No single threshold separates the two:

   | Floor | Answerable kept | Unanswerable refused |
   |---|---|---|
   | 0.50 (current) | 1.000 | 0.387 |
   | 0.52 (chosen) | 1.000 (217/217) | 0.452 (14/31) |
   | 0.53 | 0.995 (216/217) | 0.484 (15/31) |
   | 0.55 | 0.991 | 0.581 |
   | 0.60 | 0.968 | 0.710 |
   | 0.65 | 0.889 | 0.806 |
   | 0.70 | 0.705 | 0.903 |

   So the floor is not the routing signal, and it does not need to be. FR-9's routing already exists: on every plain question the Claude evaluator (`orchestration/nodes/evaluate_internal.py`) judges which retrieved passages are usable, and `route_evaluation` in `orchestration/graph.py` sends the question to the web search when information is missing. The floor only keeps obvious nonsense away from that step. 0.55 is the most this dev data supports raising the floor to. **This is a recommendation; nothing was changed.** How accurately the evaluator routes (target ≥ 0.90) is an answer-side measurement and was not taken here.

## Decisions, 2026-09-14

- **Query expansion stays on**, as the product already runs it. Accepted cost: about 9 s median retrieval time per plain question, and every plain question goes to the Claude CLI.
- **No reranker.** This departs from FR-8, which asks for an optional reranker that can be switched on and off, so it needs a PRD note rather than a silent drop. The measurement supports it: hit@5 is 0.903 here and was 1.000 on reworded questions on 9 September, so a reranker would have little to reorder.
- Scores are combined by reciprocal rank fusion (`HybridRetriever`), and the web fallback is chosen by the Claude evaluator on every call, so FR-9 is covered.
- **The score floor is 0.52**, raised from 0.5: it still keeps every answerable dev question and refuses 14 of 31 unanswerable ones, against 12 at 0.5. The results table above was measured at 0.5.

## What this is not

- **Not a consultant's gold set.** A model wrote these questions from the articles. Consultant-written questions (PRD, Week 3) replace this set, and the targets are only met when those questions and the sealed held-out side say so.
- **Not the held-out result.** The held-out side has not been run. It runs once, with `--final`, when the configuration is frozen.
- **Not the Mac mini.** Latency and memory were measured on the Intel Mac and do not transfer.
- **Not the ClickUp tables.** `clickup_chunks` and `task_comments` are different text and were not measured.

## Reproduce

Inside the backend container:

```bash
python bench/retrieval_eval.py bench/data/retrieval_gold_v1.jsonl             # dev, five configurations
python bench/retrieval_eval.py bench/data/retrieval_gold_v1.jsonl --expand    # adds query expansion
python bench/retrieval_eval.py bench/data/retrieval_gold_v1.jsonl --final     # held-out, once
```

`bench/` is not mounted into the container, so copy the script and the gold file in first, and run with `PYTHONPATH=/app/src`.
