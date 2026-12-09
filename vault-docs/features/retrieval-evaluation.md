# Retrieval evaluation

Tier 3. Built, run by hand.

Retrieval is measured on its own, apart from answer quality, and the numbers
that decide anything come from a sealed held-out split that was never used for
tuning (PRD section 13).

Code: `backend/bench/retrieval_eval.py`,
`backend/bench/data/retrieval_gold_v1.jsonl`.

## The gold set

One JSON object per line:

```json
{"id": "...", "question": "...", "relevant": ["<article url>", "..."],
 "answerable": true, "slice": "kb", "style": "..."}
```

Relevance is judged per document, by URL, because a consultant is served by the
right article and not by one particular chunk of it. An `answerable: false`
question has no relevant documents, and the retriever is right to return
nothing for it.

The current set is 340 questions written from a seeded sample of 300 articles,
300 of them answerable.

## The split

Each question's id is hashed to a permanent side: about 70 percent development
(248 questions), 30 percent held-out (92). The same id always lands on the same
side, so adding questions never moves an old one across.

**Tune on dev.** The held-out side runs only with `--final`, and the report says
so in its first line, because a held-out number somebody tuned against is a dev
number with a misleading name. The held-out split has never been run.

## Metrics

Computed on the documents in rank order, keeping the first occurrence of each
URL:

| Metric | Definition |
|---|---|
| recall@10 | Share of the relevant documents in the top ten |
| nDCG@10 | Binary relevance, log2 discount |
| MRR | 1 over the rank of the first relevant document, 0 if none |
| hit@k | Whether any relevant document is in the top k |
| abstained | Share of unanswerable questions that got no results at all |

Targets from [CLAUDE.md](../../CLAUDE.md): recall@10 at least 0.85, nDCG@10 at
least 0.70, MRR reported and trending up.

## Configurations

Each row is the product's retriever with one thing changed, so it isolates one
decision: `fusion` (the product's weights and floor, expansion off), `dense`
(keyword half off), `keyword` (dense half off and floor off), `no-floor`,
`no-cap`, and `expansion` (fusion with Claude query expansion, only with
`--expand` because it sends every question to the Claude CLI).

Each question's embedding is computed once and shared by every configuration,
so the comparison costs one Ollama call per question.

## Running it

Run inside the backend container, which has the database and Ollama:

```bash
python bench/retrieval_eval.py bench/data/retrieval_gold_v1.jsonl
python bench/retrieval_eval.py bench/data/retrieval_gold_v1.jsonl --configs fusion,dense
python bench/retrieval_eval.py bench/data/retrieval_gold_v1.jsonl --expand
python bench/retrieval_eval.py bench/data/retrieval_gold_v1.jsonl --final
python bench/retrieval_eval.py bench/data/retrieval_gold_v1.jsonl --out report.json
```

## Results, 2026-09-14

On the development split: fusion scores recall@10 0.917 and nDCG@10 0.806,
against targets of 0.85 and 0.70. Client-context questions are weakest at
0.872, and how-to questions rank the right article first only 55 percent of the
time.

Dense, keyword and fusion score almost alike on this set, because a model
writing questions from an article shares its vocabulary. That flatters the
keyword half, and it is why these numbers are a floor rather than a claim about
real traffic.

The 0.5 floor kept every answerable question but refused only 12 of 31
unanswerable ones, because off-topic questions about neighbouring tools score
like real ones (up to 0.763). That is why the floor is not the routing signal.
At 0.52 it still keeps every answerable question and refuses 14 of the 31.

Query expansion changed no question's outcome (MRR 0.773 against 0.768) and
cost a median 9.2 seconds of retrieval time against 12 milliseconds without it.
It stays on by ruling, cost accepted.

Full report and threshold sweep:
[docs/retrieval-baseline-2026-09-14.md](../../docs/retrieval-baseline-2026-09-14.md).

## Still owed

- Consultant-written questions, rather than model-written ones.
- The sealed held-out run.
- Answer-quality measurement: faithfulness, citation validity, correct
  abstention, fallback routing accuracy. None of these has a harness.

## The other bench

`backend/bench/detector_recall.py` compares sanitization detectors on one long
planted document, measuring recall and speed together, and checking that public
technology names survive. A pass means zero planted names surviving and zero
public names lost, not "close". It tests `SanitizationService` only, not the
hardened wrapper the commands use.
