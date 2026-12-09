# Manual checks

Four scripts that print what one layer of The Vault does, written while that
layer was being built. **None of them is a test and none of them runs in CI.**
Each does its work at import: opening the file runs it.

They lived under `backend/src/` until the production-hardening pass. Three of
them were named `test_*.py`, which is how pytest decides what to collect, so
`backend/src/` held four files that would have started Ollama, Postgres and the
Claude CLI had anything ever pointed a collector at it. `testpaths` points at
`backend/tests/`, so nothing did; the arrangement was one configuration line
away from being a live run.

They were kept, rather than deleted, because each one is a worked example of
how to drive a layer by hand, and because a new owner debugging retrieval wants
exactly this.

| Script | What it prints |
|---|---|
| `ask_one_question.py` | Retrieval results for one hard-coded question, then a streamed answer, through `rag_service.py` |
| `run_the_graph.py` | One question through the whole answer graph: planning, retrieval, evaluation, external review, final evidence |
| `parse_a_folder.py` | Every file in a folder through `documents.parser`, with its metadata and the first 1,000 characters |
| `call_claude.py` | Nothing. Its body has been a docstring since before this pass; it is kept as the record of how the Claude service was first driven |

`rag_service.py` was `backend/src/rag/service.py`. It is the retrieve-then-
generate path from before the answer graph existed, and `ask_one_question.py`
is the only thing that ever called it. The product builds its evidence in
`orchestration/nodes/`, not here, and the two had already drifted: this copy
has no sanitization gate, no citation validation and no abstention. Do not
reach for it; read `orchestration/graph.py` instead.

## Running one

They import the backend's modules by their flat names, so `backend/src` has to
be on the path, and they need whatever that layer needs: Ollama for
`ask_one_question.py`, Ollama plus Postgres plus the Claude CLI for
`run_the_graph.py`.

```bash
cd backend
PYTHONPATH=src .venv/bin/python ../prototypes/manual-checks/run_the_graph.py
```

`parse_a_folder.py` reads a folder called `test_files` relative to the working
directory, which is not in the repository. Point it somewhere real before
running it.
