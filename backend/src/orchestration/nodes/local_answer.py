"""The writer for `/comments` and `/clickup`.

AnswerPerQueryNode with two choices of its own: a question with no chunks is
told plainly that the answer is not in ClickUp, and the writer gets rules
that keep each answer to what ClickUp holds. Retrieval here has no relevance
floor, so an off-topic question still arrives with the nearest chunks, and
without the rules the writer could stitch an answer from unrelated tasks.
"""

from __future__ import annotations

from notion.model import PAGE_ID_RE
from orchestration.nodes.answer_per_query import AnswerPerQueryNode
from orchestration.state import VaultState

# Judged per question, so a message that mixes a good question with a bad one
# gets the good one answered and the bad one explained.
LOCAL_RULES = """\
These answers come only from {where}. Judge each question on its own:
- If the evidence does not answer it, say in one sentence that it is not in
  {where}. Do not answer it from general knowledge, and do not stretch
  evidence about something else to fit it.
- If it asks you to do something rather than tell something (create, change,
  assign, delete, send or post anything, in ClickUp, Notion or anywhere else),
  say you cannot do that because The Vault only reads and answers; it never
  changes ClickUp, Notion or anything else.
- If it asks for something unrelated to the work in {where} (a poem, a joke,
  general trivia), say you cannot help with that here because The Vault
  answers only from the company's own knowledge.
- A source whose header says "Evidence: low" does not show what was built.
  Present anything taken from it as an unverified claim and say so; never
  present it as how something was done. "Evidence: medium" is partly
  verified: say what the source links to if it links to anything. A source
  whose header says "Note: this is the request as written" describes what
  was asked for, not what was delivered."""


def where_for(state: VaultState) -> str:
    task_id = str(state.get("task_id") or "")
    source = state.get("source")
    # A Notion page id is 32 hex digits; a ClickUp task id never is.
    on_page = bool(PAGE_ID_RE.match(task_id))
    if source == "docs":
        if task_id:
            return "this Notion page" if on_page else "this ClickUp task"
        return "the Notion and ClickUp documentation"
    if source == "comments":
        if task_id:
            return "this page's comments" if on_page else "this task's comments"
        return "the ClickUp task and Notion page comments"
    if source == "notion":
        return "this Notion page" if task_id else "the Notion pages"
    return "this ClickUp task" if task_id else "the ClickUp tasks"


class LocalAnswerNode(AnswerPerQueryNode):
    def empty_answer(self, state: VaultState, position: int) -> str:
        return f"This isn't in {where_for(state)}."

    def rules_for(self, state: VaultState) -> str | None:
        return LOCAL_RULES.format(where=where_for(state))
