# ADR-004  Nothing from ClickUp leaves the machine

    Status:  PROPOSED
    Date:    2026-09-06

## Question

Everything the ClickUp connector brings in is client work: task documents,
comment threads, and the external documents tasks link to. Which models may
read it? Until now the answer was mixed: the task documents sat in the shared
corpus table, so a plain question's retrieval could hand them to Claude's
evaluate step; `/work` ran through the planner and the evaluator, both Claude;
retrieval expanded every question through the Claude CLI; `/attachment` had
Claude read a redacted copy of the opened file; and a stored `/work` answer
reached the planner as history on the next plain question in the same
conversation.

Ruled by the product owner on 2026-09-06: none of it. Ollama only, and only
where a model is needed at all.

## Decision

1. **The task documents get their own table**, `clickup_chunks`, with a
   one-time move out of `document_chunks`. The ordinary question path never
   reads it, so ClickUp text cannot reach the step that hands retrieved chunks
   to Claude. Structural, not a filter.
2. **`/clickup` reads it**, with an optional task link or id in front of the
   question that narrows retrieval to that task's documents by the prefix of
   their address; without one, the whole table.
3. **A local path in the graph** for `/clickup`, `/comments` and
   `/attachment`: retrieval (or the opened file) straight to a writer that is
   always Ollama, whatever `GENERATION_BACKEND` says. No planner, no
   evaluator, no web fallback. The retrievers for the ClickUp tables do not
   expand the question through the Claude CLI. (`/comments` was `/work` until
   2026-09-07; the old name is still accepted so a remembered command cannot
   fall through to the corpus path.)
4. **`/attachment` reads with the local model**, window by window, and no
   longer sanitizes: there is nothing to sanitize for. ADR-003 decision 4 is
   superseded.
5. **Uploads are ingested, external links are referenced.** Unchanged from
   ADR-003 as amended the same day, with one amendment on 2026-09-07 at the
   owner's request: Google Docs, Slides and Drive files a task links to are
   also fetched at poll time and indexed like uploads when they are shared
   with anyone who has the link. They remain references as well, so
   `/attachment` still opens them on request. Sheets stay references only,
   matching the xlsx exclusion. Nothing about this leaves the machine except
   the fetch itself, which the command already made.
6. **The transcript keeps the rule.** Every turn is stored with the source it
   was asked of. The history handed to the planner on a plain question is
   built from corpus turns only, so a `/clickup` answer earlier in the same
   conversation never reaches Claude as context. A turn with no recorded
   source counts as local. A local question is given no history at all:
   nothing on its path reads one.

## Consequences

- The local path makes fewer judgements than the corpus path: no planner to
  contextualise a follow-up, no evaluator to discard a weak chunk. The top
  chunks go to the writer as they are, and the writer's own rules (cite only
  what supports the claim, say when the evidence is not enough) are the only
  filter. Accepted: the alternative was a cloud model reading client work.
- Everything on these routes is as slow as Ollama on the machine. On the
  Intel development Mac a two-question attachment read took 29 minutes under
  memory pressure and under three minutes when the machine was idle.
- The sanitizer port from main stays on the branch, unused here, so the two
  branches still share one copy.
- The ordinary corpus path still sends the question and the retrieved
  HubSpot chunks to Claude. That is public documentation and the question,
  which is the remaining NFR-1 question for the team, not this ruling's.

## Rejected

- **A collection filter on the shared table.** One forgotten `WHERE` and the
  rule is gone. A separate table cannot be forgotten.
- **Sanitize and keep Claude as the reader.** Ruled out by the owner; the
  detector alone cost a minute per window on this hardware, for a wall the
  local reader does not need.
