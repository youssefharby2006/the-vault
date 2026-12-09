"""Divide what the person typed into its questions, before any command reads.

`/clickup`, `/comments` and `/attachment` answer one question per entry of
`queries`. This node fills that list with the person's own questions, word
for word, from one small Claude call. Not the corpus planner: it writes
search queries, and a stress run (2026-09-13) showed what that costs here. It
padded one question into two near-identical searches, answered twice, and
rewrote "mark that task as done" into a status lookup, so the refusal that
request needed never happened.

It also refuses, one question at a time, what cannot be carried out as
asked: a question with a link or an id inside it. References go before the
question list, where the command can resolve them. The refused question
gets a sentence saying so and the rest of the message is answered.

Only the question goes to Claude, nothing retrieved or opened, and only
while the ClickUp writer is Claude. With a detector it goes sanitized, and the
questions that come back have their names put back. Fails safe: an error, or a
question the gate cannot clean, keeps what was typed and sends nothing. The
refusals do not depend on the call and run either way.
"""

from __future__ import annotations

import json
import logging

from attachments import links
from attachments.request import ATTACHMENT_ID_RE, BARE_TASK_ID_RE
from attachments.request import EXAMPLE as ATTACHMENT_EXAMPLE
from claude.interface import ClaudeClient
from claude.model import ClaudeRequest
from orchestration.local_request import EXAMPLES
from orchestration.state import VaultState
from LLM.sanitizing_server import sanitize_texts
from sanitize.interface import Detector
from sanitize.model import SanitizationFailure

log = logging.getLogger(__name__)

SPLIT_TIMEOUT_SECONDS = 90

SPLIT_PROMPT = """Split the message below into the separate questions it asks. Do not answer them.

- Copy each question in the person's own words. Do not rephrase, shorten,
  expand, or add questions.
- One item per thing the person asked. Never merge two into one, and never
  turn one question into several.
- Every question must make sense on its own, read without the others. When a
  question leaves out something named elsewhere in the message (a client, a
  project, a task, a person, a file), copy that name into it, and change
  nothing else. For example, "when did the Fabrikam migration go live and how
  many workflows were rebuilt?" becomes "when did the Fabrikam migration go
  live?" and "how many workflows were rebuilt in the Fabrikam migration?",
  never "how many workflows were rebuilt?".
- The client or project the message is about goes into every question that
  does not already name it, even when the question names something of its
  own, such as a hub, a pipeline, a report or a team. "when did the Contoso
  rollout finish and how many records were cleaned in the Sales Hub?"
  becomes "when did the Contoso rollout finish?" and "how many records were
  cleaned in the Sales Hub in the Contoso rollout?", never "how many records
  were cleaned in the Sales Hub?".
- A request to do something ("mark that task as done") is copied as written,
  like any question.
- A message that asks one thing comes back as one item.

Return JSON only, no prose: {"questions": ["..."]}

Message:
<message>
__MESSAGE__
</message>"""

_EDGES = ".,;:!?()[]{}<>\"'`"


def reference_in(question: str) -> str | None:
    """The link or id inside this question, or None.

    Links, ClickUp attachment ids and ClickUp task ids. Not custom task ids
    (`PROJ-12`): that shape is also "COVID-19" and "GPT-4", and refusing an
    ordinary question is worse than letting an unusual one through. What a
    bare task id looks like is decided once, in `BARE_TASK_ID_RE`, so the
    command parser and this check can never disagree about "30000ms".
    """
    match = links.URL_RE.search(question)
    if match:
        return match.group(0).rstrip(_EDGES)
    for raw in question.split():
        token = raw.strip(_EDGES)
        if ATTACHMENT_ID_RE.match(token):
            return token
        if BARE_TASK_ID_RE.match(token):
            return token
    return None


def refusal_for(reference: str, source: str) -> str:
    example = ATTACHMENT_EXAMPLE if source == "attachments" else EXAMPLES.get(source, "")
    return (
        f"I didn't answer this one: `{reference}` is inside the question. "
        "Links and ids go before the question list, not inside a question, so "
        "it was not opened or looked up."
        + (f" Put it first, then the questions, for example: `{example}`" if example else "")
    )


def parse_questions(raw: str) -> list[str]:
    """The list from `{"questions": [...]}`, or [] when it is not that."""
    body = (raw or "").strip()
    start, end = body.find("{"), body.rfind("}")
    try:
        data = json.loads(body[start : end + 1]) if 0 <= start < end else None
    except ValueError:
        return []
    items = data.get("questions") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    return list(dict.fromkeys(i.strip() for i in items if isinstance(i, str) and i.strip()))


class DivideQuestionsNode:
    def __init__(self, client: ClaudeClient | None, *, detector: Detector | None = None):
        self._client = client
        self._detector = detector

    async def run(self, state: VaultState) -> dict:
        typed = [q.strip() for q in (state.get("queries") or []) if isinstance(q, str) and q.strip()]
        if not typed and (state.get("question") or "").strip():
            typed = [state["question"].strip()]
        if not typed:
            return {}

        source = state.get("source") or ""
        refusals: dict[str, str] = {}
        valid: list[str] = []
        for query in typed:
            reference = reference_in(query)
            if reference:
                refusals[query] = refusal_for(reference, source)
            else:
                valid.append(query)

        divided = await self.divide(valid) if self._client is not None and valid else valid

        update: dict = {}
        if self._client is not None or refusals:
            # Refused questions go last: the split may change how many valid
            # questions there are, so there is no position left to put them in.
            update["queries"] = divided + [q for q in typed if q in refusals]
        if refusals:
            update["refusals"] = refusals
        return update

    async def divide(self, typed: list[str]) -> list[str]:
        sanitized = None
        outgoing = typed
        if self._detector is not None:
            # The same gate as the writer's: calling the service directly
            # skipped the normalisation and the digit-run, domain and mention
            # patterns, so a phone number typed into a question went out.
            try:
                sanitized = sanitize_texts(self._detector, typed)
            except SanitizationFailure:
                log.warning("the questions could not be sanitized; not split, nothing sent")
                return typed
            outgoing = sanitized.texts

        message = outgoing[0] if len(outgoing) == 1 else "\n".join(
            f"{number}. {query}" for number, query in enumerate(outgoing, 1)
        )
        questions = await self._split(message, typed)
        if sanitized is not None and questions is not typed:
            questions = [sanitized.finish(question) for question in questions]
        return questions

    async def _split(self, message: str, typed: list[str]) -> list[str]:
        request = ClaudeRequest(
            SPLIT_PROMPT.replace("__MESSAGE__", message), "question_split", SPLIT_TIMEOUT_SECONDS
        )
        try:
            response = await self._client.run(request)
        except Exception as exc:
            log.warning("could not split the questions, answering as typed: %s", exc)
            return typed

        questions = parse_questions(response.text) if response.success else []
        if not questions:
            log.warning("the split returned nothing usable, answering as typed")
            return typed
        if len(questions) != len(typed):
            log.info("split %d typed into %d questions", len(typed), len(questions))
        return questions
