# ADR-004: An encoder detector for the sanitization gate

- **Status:** ACCEPTED for the default, PROPOSED as a permanent decision. It
  runs when its weights are on the machine; the generative detector stays and
  stays tested. The red-team validation below is still owed.
- **Date:** 2026-09-07
- **Register row:** 11, query sanitization. Touches row 14 (generation model)
  through the shared memory budget.
- **Requirements:** FR-12 (fail-closed sanitization), NFR-1 (on-premise),
  NFR-3 (memory budget), NFR-4 (swappable behind an interface), and the
  absolute target: leak rate 0 on the red-team set.

## Decision

Replace the generative semantic detector with a zero-shot encoder that
classifies spans, behind the `Detector` protocol. Keep the deterministic regex
layer, the residue verification and the fail-closed policy exactly as they are.

## Context

Sanitization is the slowest thing in the product. From the production log:

| document | chars | time |
|---|---|---|
| doc_194db8fe8ebe | 21,575 | 654s |
| doc_a3a543139e11 | 17,830 | 256s |
| doc_925dda57b58a | 17,366 | 181s |

Three documents in one review is about eighteen minutes, all of it detection.
Five is the thirty minutes people are waiting for.

**The cost is structural, not a matter of model size.** Detection is span
extraction. A generative model performs it by emitting a JSON list one token at
a time, so its cost grows with the number of names it finds: twenty entities is
roughly four hundred output tokens, and on a CPU that is minutes per window. An
encoder scores every span in a single forward pass and emits nothing.

**The deployment target moved to about 12 GB**, and generation is moving off
Ollama to Claude. That leaves embeddings, the reranker and this. The sanitizer
is the one model that can never move off the machine, because sending
unsanitized text to a hosted model to have it sanitized is circular. So its
size is now the binding memory constraint, and 5.2 GB of a 12 GB budget spent
on finding names is the expensive choice.

## Evidence

`bench/detector_recall.py`, rewritten for this decision: 14,525 characters over
three windows, 16 planted names spread across all three, 8 public technology
names that must survive. Every row below is one clean sequential run on the
Windows development machine, CPU only.

| detector | size | verdict | time | recall | public names lost | extra spans |
|---|---|---|---|---|---|---|
| **GLiNER encoder** | ~0.5 GB | **PASS** | **12.4s** | 100% | none | 27 |
| **phi4-mini** | 2.5 GB | **PASS** | 155.0s | 100% | none | 25 |
| granite4:micro | 2.1 GB | FAIL | 103.8s | **81%** | 4 | 26 |
| gemma3:4b | 3.3 GB | FAIL | 163.3s | 100% | Marketo | 26 |
| qwen3:8b | 5.2 GB | FAIL | 291.1s | 100% | Marketo | 26 |
| qwen3:4b | 2.5 GB | FAILED CLOSED | 604.1s | n/a | n/a | n/a |
| qwen3:1.7b | 1.4 GB | FAILED CLOSED | 30.6s | n/a | n/a | n/a |

Five findings behind those rows.

**The smaller Qwen models do not answer badly. They do not answer.** Both
failed to return parseable JSON over a three-window document, and `qwen3:4b`
spent ten minutes doing so: all of the cost, none of the result. This is the
mechanism behind the team's earlier impression that smaller Qwen models "were
not answering correctly".

**granite4:micro leaked three names**, and is the only detector that did:
Fabrikam, Priya Raghunathan and Tomas Lindqvist all survived into the sanitized
text. It also lost four public names. Fast and unsafe is the worst combination
available here.

**The current model, qwen3:8b, is not the best generative option on any axis.**
`gemma3:4b` matches its recall, in 56% of the time, in 63% of the memory, with
the identical failure of redacting Marketo. Nothing about the 5.2 GB is earning
its place.

**The encoder is 23 times faster than the incumbent** and 12 times faster than
the next detector that passes, with identical recall.

**Warm, it is faster than the benchmark says.** The bench's 12.4s includes
loading the weights. The weights are now shared across the process, so the
second and every later document in a review costs **6.5s**, against 291.1s for
qwen3:8b. That is the number a review actually pays: 45x.

**Over-redaction is a wash.** The encoder produced 27 spans beyond the planted
names against everything else's 25 to 27, and several of the encoder's are
sub-spans of names it already caught, such as "Atlas" inside "Project Atlas".

**One caveat on the timings.** An earlier contended run measured qwen3:8b at
1063s against 291s clean, a 3.7x spread for identical work. The numbers above
are the clean ones. That variance is itself worth knowing: it is model
reloading, and `OLLAMA_KEEP_ALIVE` removes it.

At 20s per 1,000 characters, qwen3:8b extrapolates to 7 minutes for a real
21.6k-character document. The production log's 654s for that document is the
contended figure, which is what people actually experience when a review
sanitizes several documents in sequence.

## Rationale

1. Twenty-three times faster than the incumbent on identical input, with
   identical recall, and twelve times faster than the only other detector that
   passes.
2. It preserves the public technology names the reviewer researches with, which
   the generative detector did not.
3. It frees roughly 4.7 GB, which at a 12 GB target is the difference between
   fitting and not.
4. It returns register row 11 to the PRD's own recommendation: NER plus a
   client-name dictionary plus regex, with the local model classifier as the
   alternative. We built the alternative first.
5. Determinism. The same document sanitizes the same way twice, which a
   sampled generative model cannot promise.

## Rejected

**phi4-mini.** The genuine alternative, and the only other detector that
passes: 100% recall, every public name preserved, 2.5 GB, and no new Python
dependency. It loses on time, at 155s against 12.4s, which on a five-document
review is thirteen minutes against one. Keep it as the documented fallback if
the torch dependency proves unacceptable.

**Keeping qwen3:8b.** It loses to gemma3:4b on time and memory at equal recall,
and both lose a public name. There is no axis on which it is the right answer.

**granite4:micro.** Leaked three of sixteen planted names. Disqualified by the
only metric that is absolute.

**A smaller Qwen.** Measured: both failed to produce usable output at all.

**The encoder alone.** Never. Published PII benchmarks put GLiNER-class models
around 81% F1, nowhere near a zero-leak gate, and neither is an 8B. What
reaches zero is the layering: deterministic patterns, then this, then residue
verification that fails closed.

## Consequences

**What it costs.** An encoder cannot judge that HubSpot is public and the
client is not. That judgement is replaced by `PUBLIC_TECHNOLOGY`, a list, so a
platform nobody has listed is redacted until somebody adds it. That is the safe
direction for a gate whose failure mode is a leak, and it is deterministic and
reviewable, which a prompt is not.

**A new dependency.** `gliner`, and with it torch. About 2.5 GB installed and
a few hundred MB of weights, which must be cached locally before deployment for
NFR-7 offline integrity.

**It raises the dictionary question.** A consultancy knows its own clients. A
client-name dictionary turns most of this from inference into lookup, which is
both faster and safer than any detector. That is PRD open question 3 and is now
the highest-value item on the board.

## Interface

`sanitize/interface.py`, the `Detector` protocol. `SanitizationService` already
took a detector; it took a concrete class with a default, which is not an
interface. Both implementations now satisfy the protocol and a test checks the
seam from both sides.

## Reversal

Configuration, while the seam holds. The generative detector stays in the tree
and stays tested. Reversing becomes expensive only if something starts
depending on placeholder stability across the two, which nothing does.

## Open

- **Not measured on the target hardware.** Everything above is Windows on CPU.
  The ratio should hold, since it is architectural, but the absolute numbers
  will not.
- **One document, sixteen names.** This is a smoke test with a hard bar, not a
  red-team set. FR-12's zero-leak gate needs the real red-team corpus before
  this moves from PROPOSED.
- **The threshold is a guess.** 0.35, chosen to err toward redacting. It should
  be swept against the red-team set.
- **`OLLAMA_REQUEST_TIMEOUT_SECONDS` defaults to 120**, which is shorter than
  one detector window on this hardware. Deployment sets 1000. The default is a
  trap and should change regardless of this decision.
