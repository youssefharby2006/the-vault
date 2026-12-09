# Sanitization gate

Tier 1. Built. Everything that must not leave the machine in the clear passes
through it before a model off this machine sees it.

Code: `backend/src/sanitize/`, `backend/src/LLM/sanitizing_server.py`.
Decision: ADR-004 (sanitization detector).

## What it does

Client names, people, emails, keys, credentials, addresses and identifiers are
replaced with placeholders such as `[[CLIENT_1]]` before the prompt is sent,
and the originals are put back into the answer as it streams. A prompt that
cannot be cleaned confidently is not sent at all (FR-12, fail closed).

## Two paths, with different protections

**The hardened path**, used by the commands and `/attachment`:
`SanitizingServer` and `sanitize_texts` in `LLM/sanitizing_server.py`.

1. Normalise: NFKC, strip invisible characters, escape any literal placeholder
   already in the text so restoration cannot be confused.
2. Add extra shapes as entities: runs of seven or more digits (dates excepted),
   web addresses without a scheme, and `@mentions`.
3. Detect, with three detectors combined by `CombinedDetector`: the regex
   patterns in `sanitize/patterns.py`, the client-name list in
   `sanitize/client_names.py`, and the GLiNER encoder in
   `sanitize/ner_detector.py` (`knowledgator/gliner-pii-base-v1.0`, threshold
   0.15).
4. Register one placeholder per spelling and substitute. Per spelling, not per
   entity, so restoration puts back exactly what was replaced.
5. Verify: `find_residue` and `OUTBOUND_CHECKS` in `sanitize/verify.py` refuse
   the send if anything detected survives, and a final sweep replaces or
   refuses any identifier shape left over.
6. Send, then restore placeholders as tokens stream back.

System messages, which are the product's own rules, pass unredacted with a
note explaining the placeholders. `GuardedDetector` loads the model once and
runs at most `SANITIZER_MAX_CONCURRENT` (2) detections at a time, because
sixteen at once ran the container out of memory.

**The plain service path**, used by the document reviewer and the proposal
builder: `SanitizationService` in `sanitize/service.py` with
`default_detector`. It has none of the hardening above: no client-name list, no
normalisation, no extra shapes, no final sweep, no concurrency cap, and in
`auto` mode it can fall back to the generative detector. The VM forces
`SANITIZER_DETECTOR=encoder`, and the deploy preflight refuses anything else.

## What is and is not sanitized

| Path | Goes to | Sanitized |
|---|---|---|
| Plain question: plan, evaluate, expand, answer | Claude, and Gemini when configured | No, by ruling 2026-09-16 |
| Plain question: web fallback queries | Tavily | No. Built from the missing-information list |
| `/clickup`, `/notion`, `/docs`, `/comments`: split and answer | Claude | Yes, hardened path |
| `/attachment`: reader and writer | Claude | Yes, hardened path |
| Reviewer: analysis, review, synthesis | Claude | Yes, plain service path |
| Reviewer: web research | Tavily | Refused if the query holds a placeholder or identifier |
| Proposal builder | Claude, and Tavily when drafting | Yes, plain service path |
| Embeddings and detection | Local Ollama and GLiNER | Never leaves |

The plain question path is unsanitized deliberately: the corpus half is
HubSpot's public documentation, and client work has its own commands. The
residual risk, recorded rather than argued away, is that this split is
convention and not enforcement. Nothing stops a consultant typing a client name
into a plain question. If that needs closing, the machinery exists: route
`/ask` through the same `sanitize_texts`, or keep `/ask` on Ollama.

## The detector

`SANITIZER_DETECTOR` picks which detector the plain service path uses:

| Value | Behaviour |
|---|---|
| `auto` | The encoder when its weights are on the machine, the generative model otherwise. The code default |
| `encoder` | The encoder, or fail. What the VM uses |
| `generative` | `SANITIZER_MODEL` through Ollama. What the tests use, so a unit test does not need half a gigabyte of weights |

The hardened path never uses the generative fallback: missing weights must stop
the send, not quietly change which model guards it. Without them, the gate
refuses every prompt and the backend says so at ERROR on start.

Measured on a three-window document: the encoder caught every planted name in
12.4 seconds and kept every public technology name, against 291.1 seconds and
one lost name for `qwen3:8b`.

The backend image caches the weights at build time with `HF_HUB_OFFLINE=1`, and
the VM verifies an offline inference before the API starts. A host-run backend
downloads them on first use, which matters for any claim about offline
integrity.

## The client-name list

`SANITIZER_CLIENT_NAMES_FILE` names a gitignored file with one client name per
line. It sits beside GLiNER through `CombinedDetector`, is re-read when the
file changes, is matched as whole phrases, and is never split into pieces. The
cache keys on mtime, size and inode, and an empty read never replaces a
non-empty list.

It is the only defence against a client named like a tool ("Gong", "Breeze") or
made of ordinary words ("May Head"), which no encoder can see. **It is empty
until somebody fills it**, and the backend warns at startup when it is. Who
owns it is an open question in [CLAUDE.md](../../CLAUDE.md).

## Measured

Red-team runs, each on its own case set:

| Set | Result |
|---|---|
| Original tuning set, 242 planted secrets | 0 leaked (48 before the fixes), 5 public words lost |
| Black box, 103 realistic cases | 1 leaked (a name typed with spaces between its letters) |
| White box, 217 cases built against the code | 6 leaked: clients named exactly like a tool, a name made only of ordinary words, and 2,600 characters with no whitespace |
| Final independent set, 124 cases | 0 leaked, 0 refused, 55 public words lost |

Latency on an Intel Mac: p50 0.10 s and p95 3.5 s per prompt.

Those sets are no longer independent, because their findings were fixed and
re-run on their own cases. **Nothing has been measured on real traffic.**

## Decisions on record

- Money amounts stay visible; HubSpot record IDs are redacted.
- ClickUp chunks are stored raw and sanitized at generation time. A parse-time
  credential filter was built, found to be a second place deciding what is
  confidential and worse at it, and removed.
- An empty client-name list warns and sends rather than refusing.
- A place name inside an address is redacted with it.
- A word that is also a listed client name comes back with the client's
  capitalisation.

## Watch out

- `backend/src/sanitize/` is shared with `main` and has diverged from it. A
  change here is owed to `main` as well; [CLAUDE.md](../../CLAUDE.md) lists
  what is outstanding.
- The plain service path is weaker than the hardened one. Prefer
  `sanitize_texts` for anything new.
- `bench/detector_recall.py` measures `SanitizationService` only, not the
  hardened wrapper.
