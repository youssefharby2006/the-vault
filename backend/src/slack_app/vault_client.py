"""Authenticated Slack question and readiness calls to its scoped API routes.

The API answers a non-streaming request with a single JSON body:

    {"answer": "...", "sources": [{"id": 1, "title": "...", "url": "...",
                                   "source": "internal" | "external"}], ...}

or, on failure, with an error body and a non-2xx status:

    {"error": {"message": "...", "code": "..."}}

Parsing is defensive: unknown fields are ignored and a malformed source is
dropped rather than failing the whole answer.
"""

import asyncio
import logging
from dataclasses import dataclass

import httpx

logger = logging.getLogger("vault.slack")

# The one error code whose message is the product's own wording, written to be
# shown to the person who asked: a command Slack does not run, a question that
# is empty, a task named by the wrong kind of id. Everything else is a failure.
INVALID_REQUEST = "invalid_request"


async def is_ready(api_url: str, *, service_token: str = "") -> bool:
    """Check API readiness without generating an answer; bound the whole check."""
    try:
        async with asyncio.timeout(5):
            async with httpx.AsyncClient(timeout=5) as client:
                response = await client.get(f"{api_url}/api/integrations/slack/status",
                    headers={"Authorization": f"Bearer {service_token}"})
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError, TimeoutError) as exc:
        logger.warning("Vault readiness check failed error=%s", type(exc).__name__)
        return False
    ready = (
        isinstance(payload, dict)
        and payload.get("status") == "ok"
        and all(payload.get(key) is True for key in ("generation", "retriever_loaded", "graph_ready"))
    )
    if not ready:
        logger.warning("Vault readiness check failed error=NotReady")
    return ready


@dataclass(frozen=True)
class Source:
    id: int
    title: str
    url: str | None
    # A public web page fetched by the fallback, not company knowledge. The
    # message has to say so (FR-13), so the flag travels with the source.
    external: bool = False


@dataclass(frozen=True)
class Answer:
    text: str
    sources: list[Source]


class VaultError(Exception):
    """The API replied, but not with an answer.

    `code` is the API's error code when it sent one. `message` is what it
    said, which is shown to the asker only for INVALID_REQUEST.
    """

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status

    @property
    def is_invalid_request(self) -> bool:
        return self.code == INVALID_REQUEST


def _parse_source(value: object) -> Source | None:
    if not isinstance(value, dict):
        return None

    source_id = value.get("id")
    title = value.get("title")
    url = value.get("url")
    if not isinstance(source_id, int) or not isinstance(title, str):
        return None
    if url is not None and not isinstance(url, str):
        url = None

    return Source(id=source_id, title=title, url=url,
                  external=value.get("source") == "external")


def _error_from(payload: object, status: int | None = None) -> VaultError | None:
    """The VaultError an error body describes, or None when it is not one."""
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if not isinstance(error, dict):
        return None
    message = error.get("message")
    if not isinstance(message, str) or not message:
        message = "The Vault could not answer that."
    code = error.get("code")
    return VaultError(message, code=code if isinstance(code, str) else None, status=status)


def parse_answer(payload: object) -> Answer:
    """Turn the question response JSON into an Answer, or raise VaultError."""
    if not isinstance(payload, dict):
        raise VaultError("The Vault returned an unexpected response.")

    error = _error_from(payload)
    if error is not None:
        raise error

    text = payload.get("answer")
    if not isinstance(text, str):
        raise VaultError("The Vault returned a response without an answer.")

    sources: list[Source] = []
    raw_sources = payload.get("sources")
    if isinstance(raw_sources, list):
        for value in raw_sources:
            source = _parse_source(value)
            if source is not None:
                sources.append(source)

    return Answer(text=text, sources=sources)


async def ask(question: str, api_url: str, timeout_seconds: float, *, service_token: str = "") -> Answer:
    """Ask the Vault one question and wait for the complete answer.

    Raises httpx.TimeoutException or httpx.HTTPError when the API cannot be
    reached, and VaultError when it replies with an error or an unusable body.
    """
    timeout = httpx.Timeout(10.0, read=timeout_seconds)
    body = {"question": question, "stream": False}

    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            f"{api_url}/api/integrations/slack/ask", json=body,
            headers={"Authorization": f"Bearer {service_token}"},
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise VaultError(
            f"The Vault returned a non-JSON response (HTTP {response.status_code}).",
            status=response.status_code,
        ) from exc

    if response.status_code != 200:
        # A refusal carries its reason in the body. Anything else the API
        # would not say to the asker, and neither does this.
        raise _error_from(payload, response.status_code) or VaultError(
            f"The Vault could not accept the service request (HTTP {response.status_code}).",
            status=response.status_code,
        )

    return parse_answer(payload)
