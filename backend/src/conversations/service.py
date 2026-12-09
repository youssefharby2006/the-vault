"""What a conversation is allowed to be, and who may do what to it.

No HTTP here, and no SQL. The rules:

  * **A conversation belongs to exactly one person.** Everything below takes a
    user id, and "not yours" and "does not exist" produce the same answer, so
    the API cannot be used to discover that a conversation id is real.
  * **A title is display text.** It arrives from a browser, is rendered in a
    sidebar, and goes nowhere near a query, so it is capped and stripped of
    control characters rather than trusted or escaped.
  * **A conversation comes into existence with its first question.** There is no
    flow that creates an empty one and leaves it in someone's sidebar.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime

from conversations import store
from conversations.model import Conversation, ConversationSummary, Message
from orchestration.commands import PLANNER_SOURCES

log = logging.getLogger(__name__)

TITLE_MAX_LENGTH = 80
DEFAULT_TITLE = "New conversation"

# How many past turns reach the planner. Six is three exchanges, which is what
# it takes to resolve "and the second one?" without paying for a transcript
# that pushes the retrieved evidence out of the context window.
HISTORY_TURNS = 6

# A title is rendered, never executed. Control characters are stripped because
# a newline in a sidebar row breaks the row, not because it is dangerous.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


class ConversationNotFound(Exception):
    """No such conversation for this person.

    One exception for both "it does not exist" and "it is someone else's",
    because telling them apart is exactly what an id-guessing attack needs.
    """


def clean_title(raw: object) -> str:
    """Make a submitted title safe to store and sensible to render."""
    if not isinstance(raw, str):
        return DEFAULT_TITLE

    title = _CONTROL_CHARACTERS.sub(" ", raw)
    title = re.sub(r"\s+", " ", title).strip()

    if not title:
        return DEFAULT_TITLE

    if len(title) > TITLE_MAX_LENGTH:
        # Cut on a word boundary where there is one near the end, so a title is
        # never truncated mid-word when it did not have to be.
        head = title[:TITLE_MAX_LENGTH]
        space = head.rfind(" ")
        title = (head[:space] if space > TITLE_MAX_LENGTH * 0.6 else head).rstrip()
        title = f"{title}…"

    return title


def derive_title(question: str) -> str:
    """A fallback title, for a client that did not send one.

    Deliberately cruder than the browser's `titleFromMessage`, which is
    sentence-aware and is what actually produces the titles people see. This
    exists so a conversation created by curl is not called "New conversation"
    forever, not to compete with it.
    """
    return clean_title(question)


def list_conversations(user_id: str) -> list[ConversationSummary]:
    return store.list_for_user(user_id)


def get_conversation(conversation_id: str, user_id: str) -> Conversation:
    found = store.get(conversation_id, user_id)
    if found is None:
        raise ConversationNotFound(conversation_id)
    return found


def create_conversation(user_id: str, *, title: object = None) -> ConversationSummary:
    return store.create(user_id, title=clean_title(title))


def delete_conversation(conversation_id: str, user_id: str) -> None:
    """Remove a conversation and everything said in it.

    A real delete, not a hidden flag. Someone who asks to remove a conversation
    containing client detail should get a removal; leaving the rows in place and
    filtering them out of a list is what makes a data request embarrassing to
    answer. The messages go with it through the schema's cascade.
    """
    if not store.delete(conversation_id, user_id):
        raise ConversationNotFound(conversation_id)


# ------------------------------------------------------------------ titles

TITLE_FROM_QUESTION_LENGTH = 60
_SENTENCE_END = re.compile(r"(?<=[.!?])\s")
_TRAILING_PUNCTUATION = re.compile(r"[\s.,;:!?]+$")


def title_from_question(question: object) -> str | None:
    """A sidebar title made from the start of a question.

    The first sentence when it fits, since a question's first sentence is
    almost always its subject; otherwise the start, cut on a word. Trailing
    punctuation goes, because a column of titles ending in question marks
    reads noisier than it is. None when there is nothing to make one from.
    The browser's `titleFromMessage` follows the same rules.
    """
    if not isinstance(question, str):
        return None
    flat = re.sub(r"\s+", " ", _CONTROL_CHARACTERS.sub(" ", question)).strip()
    if not flat:
        return None

    limit = TITLE_FROM_QUESTION_LENGTH
    first = _SENTENCE_END.split(flat, maxsplit=1)[0]
    if len(first) <= limit:
        title = _TRAILING_PUNCTUATION.sub("", first)
    else:
        head = flat[:limit]
        space = head.rfind(" ")
        head = head[:space] if space > limit * 0.5 else head
        head = _TRAILING_PUNCTUATION.sub("", head)
        title = f"{head}…" if head else ""

    if not title:
        return None
    return title[0].upper() + title[1:]


def retitle_from_plan(
    conversation_id: str, user_id: str, contextualized_question: object
) -> str | None:
    """Name a new conversation after the planner's reading of its first question.

    The browser names a conversation from the words typed, which is instant
    and often a fragment. The planner's contextualized question is the same
    request made standalone, so it says better what the thread is about.
    Called once, for the question that created the conversation. A local
    command skips the planner, so its conversation keeps the browser's title.

    Returns the title written, or None when there was nothing to write.
    """
    title = title_from_question(contextualized_question)
    if title is None:
        return None
    return title if store.set_title(conversation_id, user_id, title) else None


# ------------------------------------------------------------------ search

SEARCH_MIN_LENGTH = 2
SEARCH_MAX_LENGTH = 200
_SNIPPET_BEFORE = 40
_SNIPPET_AFTER = 100


@dataclass(frozen=True)
class SearchHit:
    id: str
    title: str
    updated_at: datetime
    snippet: str | None

    def public(self) -> dict:
        """The shape the browser is given, alongside ConversationSummary's."""
        return {
            "id": self.id,
            "title": self.title,
            "updatedAt": self.updated_at.isoformat(),
            "snippet": self.snippet,
        }


def search_conversations(user_id: str, text: object) -> list[SearchHit]:
    """This person's conversations whose title or transcript contains `text`.

    A query shorter than two characters answers nothing rather than every
    conversation: one letter matches all of them and tells the person nothing.
    """
    if not isinstance(text, str):
        return []
    query = re.sub(r"\s+", " ", text).strip()[:SEARCH_MAX_LENGTH]
    if len(query) < SEARCH_MIN_LENGTH:
        return []

    return [
        SearchHit(
            id=row["id"],
            title=row["title"] or DEFAULT_TITLE,
            updated_at=row["updated_at"],
            snippet=snippet_around(row.get("match"), query),
        )
        for row in store.search(user_id, query)
    ]


def snippet_around(content: object, query: str) -> str | None:
    """A stretch of a turn around the first place `query` appears, or None."""
    if not isinstance(content, str) or not content:
        return None
    flat = re.sub(r"\s+", " ", content).strip()
    at = flat.lower().find(query.lower())
    if at < 0:
        return None

    start = max(0, at - _SNIPPET_BEFORE)
    end = min(len(flat), at + len(query) + _SNIPPET_AFTER)
    # Cut on words where there is one nearby, so the snippet starts and ends
    # whole rather than mid-word.
    if start > 0:
        space = flat.find(" ", start)
        if 0 <= space < at:
            start = space + 1
    if end < len(flat):
        space = flat.rfind(" ", at + len(query), end)
        if space > 0:
            end = space

    lead = "…" if start > 0 else ""
    tail = "…" if end < len(flat) else ""
    return f"{lead}{flat[start:end]}{tail}"


# ---------------------------------------------------------------- the turn


def resolve_target(
    *, conversation_id: object, user_id: str, question: str, title: object
) -> tuple[str, bool]:
    """Find or create the conversation a question belongs to.

    Returns the id and whether it was just created, which is what tells the
    browser to put a new row in the sidebar rather than reorder an existing one.

    A conversation id that is not this person's raises rather than silently
    starting a new conversation: quietly writing someone's question somewhere
    other than where they think they wrote it is worse than an error.
    """
    if isinstance(conversation_id, str) and conversation_id.strip():
        target = conversation_id.strip()
        if not store.owns(target, user_id):
            raise ConversationNotFound(target)
        return target, False

    created = store.create(
        user_id,
        title=clean_title(title) if title else derive_title(question),
    )
    return created.id, True


def record_question(
    conversation_id: str,
    *,
    question: str,
    attachment: dict | None = None,
    source: str | None = None,
) -> Message:
    """Store the person's turn.

    Written before the answer is attempted, so a question survives a crash, a
    disconnect or a model that never responds. A transcript that loses the
    question but keeps the failure is not a transcript.

    `source` is the corpus the question was aimed at, as `/api/ask` resolved
    it from the command typed. It decides whether the turn may later be shown
    to the planner (`history_for_prompt`). A caller that does not say is
    recording a turn the planner will never see.
    """
    metadata: dict = {}
    if attachment:
        metadata["attachment"] = attachment
    if source:
        metadata["source"] = source

    return store.append(
        conversation_id,
        role="user",
        content=question,
        metadata=metadata,
    )


def record_answer(
    conversation_id: str,
    *,
    answer: str,
    sources: list[dict] | None = None,
    model: str | None = None,
    latency_ms: int | None = None,
    error: str | None = None,
    source: str | None = None,
) -> Message | None:
    """Store the assistant's turn, if there is one worth storing.

    Returns None when the turn produced no text at all. An empty assistant row
    would render as a blank bubble on reload, which reads as the system having
    said nothing rather than having failed, and the question above it already
    tells the honest story.

    A partial answer *is* stored, with `error` recorded alongside it, so a
    truncated answer is never presented later as a complete one.

    `source` is the corpus the answer was written from, the same value as on
    the question it answers, and it means the same thing: an answer written
    from ClickUp work is never shown to the planner.
    """
    if not answer.strip():
        return None

    metadata: dict = {}
    if sources:
        metadata["sources"] = sources
    if error:
        metadata["error"] = error
    if source:
        metadata["source"] = source

    return store.append(
        conversation_id,
        role="assistant",
        content=answer,
        retrieved_chunk_ids=_chunk_ids(sources),
        model=model,
        latency_ms=latency_ms,
        metadata=metadata,
    )


def _chunk_ids(sources: list[dict] | None) -> list[str]:
    """Pull the chunk identifiers out of the citation list.

    The graph's sources carry a title and a url, not a chunk id, so this is
    best-effort today and returns an empty list for most answers. The column
    exists because "show me the evidence behind what it said on Tuesday" is the
    question an auditor asks, and it cannot be answered retroactively.
    """
    if not sources:
        return []
    return [
        str(source["chunk_id"])
        for source in sources
        if isinstance(source, dict) and source.get("chunk_id")
    ]


def history_for_prompt(conversation_id: str, *, user_id: str) -> list[dict]:
    """The last few turns the planner may see, shaped as `VaultState["history"]`.

    This is the point of persisting messages at all: the plan node already
    contextualizes a question against prior turns, and until now nothing gave
    it any. A follow-up like "what about the second one" has been unanswerable
    by construction.

    The current question is deliberately not in here. It is passed separately,
    and including it would have the planner treat the thing being asked as
    context for itself.

    Only turns recorded from a source in PLANNER_SOURCES are in here. The
    planner is a Claude call, and a `/clickup`, `/work` or `/attachment` turn
    is client work: the answer was written from ClickUp and the question names
    the task. Those turns stay in the transcript, where the person reads them,
    and never in this list. A turn with no recorded source, which is every turn
    written before sources were recorded, is left out too: the safe reading of
    "unknown" is "local".

    `user_id` is passed down to the query rather than assumed from the caller
    having checked: this list goes straight into a prompt, so a conversation
    belonging to someone else would be another person's work in it.
    """
    turns = store.recent_turns(
        conversation_id,
        user_id=user_id,
        limit=HISTORY_TURNS,
        sources=PLANNER_SOURCES,
    )
    return [{"role": turn.role, "content": turn.content} for turn in turns]
