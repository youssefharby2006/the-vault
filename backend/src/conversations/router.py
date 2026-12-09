"""HTTP shapes for conversations. No policy, no SQL.

Every endpoint here depends on `auth.deps.current_user`, so there is no
unauthenticated path to a conversation and no endpoint that takes a user id from
the request body. The signed-in person *is* the scope.

Messages are not written here. They are written by `/api/ask`, because that is
where the turn actually happens and where the server knows the latency, the
model and the evidence. An endpoint that let a client post an arbitrary
assistant message would make the transcript a record of what the client claimed
rather than of what the system said.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from auth import deps as auth_deps
from auth.model import Authenticated
from conversations import service
from conversations.service import ConversationNotFound

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/conversations", tags=["conversations"])


class CreateBody(BaseModel):
    # Generous next to the 80-character cap in the service, which does the
    # actual trimming. This only stops a megabyte of title reaching it.
    title: str | None = Field(default=None, max_length=500)


def _not_found() -> JSONResponse:
    """The same answer for "no such conversation" and "not yours".

    Distinguishing them would turn this endpoint into a way of testing whether
    a conversation id is real, one guess at a time.
    """
    return JSONResponse(
        {
            "error": {
                "code": "not_found",
                "message": "That conversation does not exist.",
            }
        },
        status_code=status.HTTP_404_NOT_FOUND,
    )


def _unavailable() -> JSONResponse:
    return JSONResponse(
        {
            "error": {
                "code": "conversations_unavailable",
                "message": "Your conversations could not be loaded right now.",
            }
        },
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


@router.get("")
async def list_conversations(
    caller: Authenticated = Depends(auth_deps.current_user),
) -> JSONResponse:
    """This person's conversations, most recently active first."""
    try:
        summaries = await asyncio.to_thread(
            service.list_conversations, caller.user.id
        )
    except Exception:
        log.exception("Could not list conversations")
        return _unavailable()

    return JSONResponse({"conversations": [item.public() for item in summaries]})


@router.post("")
async def create_conversation(
    body: CreateBody,
    caller: Authenticated = Depends(auth_deps.current_user),
) -> JSONResponse:
    """Start an empty conversation.

    The product does not use this: `/api/ask` creates one with the first
    question, so an abandoned draft never reaches the sidebar. It exists for a
    client that wants the id before it has the question.
    """
    try:
        created = await asyncio.to_thread(
            service.create_conversation, caller.user.id, title=body.title
        )
    except Exception:
        log.exception("Could not create a conversation")
        return _unavailable()

    return JSONResponse(
        {"conversation": created.public()}, status_code=status.HTTP_201_CREATED
    )


@router.get("/search")
async def search_conversations(
    q: str = Query(default="", max_length=service.SEARCH_MAX_LENGTH),
    caller: Authenticated = Depends(auth_deps.current_user),
) -> JSONResponse:
    """This person's conversations whose title or messages contain `q`.

    Declared before `/{conversation_id}`, which would otherwise take "search"
    for an id. The query is not logged: it is often a client's name (FR-30).
    """
    try:
        hits = await asyncio.to_thread(
            service.search_conversations, caller.user.id, q
        )
    except Exception:
        log.exception("Could not search conversations")
        return _unavailable()

    return JSONResponse({"results": [hit.public() for hit in hits]})


@router.get("/{conversation_id}")
async def get_conversation(
    conversation_id: str,
    caller: Authenticated = Depends(auth_deps.current_user),
) -> JSONResponse:
    """One conversation and its transcript."""
    try:
        conversation = await asyncio.to_thread(
            service.get_conversation, conversation_id, caller.user.id
        )
    except ConversationNotFound:
        return _not_found()
    except Exception:
        log.exception("Could not read conversation %s", conversation_id)
        return _unavailable()

    return JSONResponse({"conversation": conversation.public()})


@router.delete("/{conversation_id}")
async def delete_conversation(
    conversation_id: str,
    caller: Authenticated = Depends(auth_deps.current_user),
) -> JSONResponse:
    """Remove a conversation and everything said in it.

    A real delete, not the archive flag. Someone who asks to delete a
    conversation containing client detail should get a delete; leaving the rows
    in place and hiding them is the behaviour that makes a data request
    embarrassing to answer.
    """
    try:
        await asyncio.to_thread(
            service.delete_conversation, conversation_id, caller.user.id
        )
    except ConversationNotFound:
        return _not_found()
    except Exception:
        log.exception("Could not delete conversation %s", conversation_id)
        return _unavailable()

    return JSONResponse({"ok": True})
