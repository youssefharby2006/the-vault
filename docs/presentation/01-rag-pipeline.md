# The Answer Engine

How a consultant's question becomes a trustworthy, cited answer.

---

## The problem this solves

A consultant on a client call needs an answer in seconds, and needs to know
whether to trust it. Searching HubSpot's documentation by hand takes minutes.
Asking a general AI assistant gives a confident answer that may be invented,
with nothing to check it against.

The Vault answers from the company's own knowledge, shows where every claim
came from, and says "I don't know" when it should.

**The single measure of success: a consultant uses it live, on a client call,
and trusts the answer.**

---

## What happens when someone asks a question

| Step | What it does |
|---|---|
| 1. Understand | Rewrites the question into better search terms, expanding acronyms and synonyms |
| 2. Search | Looks through the knowledge base two different ways at once |
| 3. Judge | Decides whether what it found actually answers the question |
| 4. Route | Answers internally, searches the public web, or admits it cannot answer |
| 5. Write | Produces an answer built only from evidence it found |
| 6. Cite | Attaches the source of every claim, clickable |

The whole thing is a fixed pipeline. There is no autonomous agent deciding what
to do next, which means every answer follows the same auditable path.

---

## Why we search two ways at once

Two search methods with opposite strengths, combined:

**Meaning-based search** understands that "how do I stop emails going to
everyone" and "suppression list configuration" are the same question. It is
strong on intent and weak on exact terms.

**Keyword search** finds the precise term. If a consultant types a specific
property name or error code, this is what catches it. Strong on exact matches,
blind to paraphrase.

Neither is reliable alone. The results from both are merged into one ranked
list, weighted toward meaning-based search, which measured better on our test
set.

---

## How we stop it inventing things

This is the part that matters most for trust, and it works on three levels.

**A quality floor on evidence.** Every retrieved passage carries a similarity
score. Anything below the floor is discarded before the writer ever sees it.
Asked "what is the capital of France", the system now returns no passages at
all and answers honestly, where previously it would return unrelated HubSpot
documentation and try to build something from it.

The floor was calibrated against real questions: 160 questions the corpus
demonstrably answers scored 0.555 at the lowest, and 12 it cannot answer at all
scored 0.433 at the highest. The floor sits in the gap between those two
populations. Measured across 150 identical questions, applying it cost nothing
in answer quality.

**A judge before the writer.** Retrieved passages are assessed for whether they
genuinely answer the question. If the evidence is insufficient, the question is
routed elsewhere rather than answered thinly.

**Citations validated, not decorative.** Every claim traces to a source with a
title, a URL and a heading path. A citation marker that does not resolve to a
real supplied source is caught rather than displayed.

---

## When the answer is not in our knowledge

The system tells the user before it looks outside, then:

1. Strips every confidential detail from the question (client names, portal
   IDs, emails, keys)
2. Refuses to proceed if it cannot confidently clean the question
3. Searches the public web and reads the pages it finds
4. Answers only from what it actually fetched
5. Labels the answer clearly as externally sourced, visually distinct, with
   public links and timestamps

If the public web has no reliable answer either, it says so plainly and logs a
content gap, which tells us what our knowledge base is missing.

**Refusing to answer is a feature, not a failure.** An honest "not found" is a
shippable outcome. A confident wrong answer on a client call is not.

---

## What we measured

Tested against 340 questions written in a consultant's voice from a sample of
300 real articles.

| Measure | Target | Result |
|---|---|---|
| Found the right document in the top 10 | 85% | **91.7%** |
| Ranking quality of those results | 0.70 | **0.806** |

Both targets are cleared.

**The honest caveat:** those questions were model-written from the articles
themselves, so they share vocabulary with the source. That flatters the result.
These numbers are a floor, not a promise about live traffic. Questions written
by real consultants, and a sealed held-out test, are still owed.

**Known weak spots**, from the same measurement: client-context questions score
lowest at 87.2%, and "how do I" questions put the single best article first only
55% of the time. The right answer is usually in the top few, but not always
first.

---

## Decisions worth explaining

**No reranker.** A reranker is a second-pass model that reorders results. We
measured that our results are already well ordered: the correct document is in
the top 5 essentially always on reworded questions, and 90.3% of the time on the
harder test set. A reranker would have had very little to reorder, and it costs
memory and time on a single shared machine. We chose not to add one.

**Query expansion stays on** despite costing about 9 seconds per question. It
did not change any single outcome in testing, but the cost was accepted as
insurance for vocabulary we have not seen yet.

**Generation currently runs through a cloud model.** The original design called
for everything to run on our own hardware. Local generation proved unusable on
the target machine, so the team chose a working product over a compliant one
that nobody could use. This is a deliberate, documented deviation that needs
sign-off, not something that slipped through. Client material from ClickUp is
handled differently and never reaches a cloud model without being stripped of
identifying detail first.

---

## Where it stands

Working end to end: search, judging, routing, answering, citations, honest
refusal, the public web fallback, and conversation history.

Not yet done: the sealed held-out evaluation, consultant-written test questions,
and measuring how accurately the router chooses between internal, external and
"cannot answer".
