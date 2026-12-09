"""Observe answer completion, including streaming errors and disconnects."""
import asyncio
from contextlib import aclosing
from contextvars import ContextVar
from functools import wraps
import time

from starlette.responses import StreamingResponse
from observability.metrics import PATHS, metrics

_answer = ContextVar("vault_answer_observation", default=None)


def record_answer_path(path):
    """Say which route the answer in progress took. Call it from inside one.

    The route is known only to the code producing the answer, not from the
    events it yields, so that code reports it here once it is decided. A value
    outside PATHS is recorded as "unknown" rather than trusted as a label, and
    outside an observed answer the call does nothing.
    """
    observation = _answer.get()
    if observation is not None:
        observation["path"] = path if path in PATHS else "unknown"


def observe_answers(function):
    """Count one outcome and duration when an answer iterator closes."""
    @wraps(function)
    async def observed(*args, **kwargs):
        started = time.perf_counter()
        observation = {"outcome": "cancelled", "path": "unknown"}
        token = _answer.set(observation)
        try:
            async with aclosing(function(*args, **kwargs)) as events:
                async for name, payload in events:
                    if name == "error":
                        observation["outcome"] = "error"
                    elif name == "done" and observation["outcome"] != "error":
                        observation["outcome"] = "success"
                    yield name, payload
        except asyncio.CancelledError:
            if observation["outcome"] != "error":
                observation["outcome"] = "cancelled"
            raise
        except GeneratorExit:
            # Non-streaming callers intentionally close after receiving done.
            raise
        except BaseException:
            observation["outcome"] = "error"
            raise
        finally:
            metrics.answers.labels(observation["outcome"]).inc()
            metrics.duration.labels(observation["outcome"], observation["path"]).observe(
                time.perf_counter() - started
            )
            _answer.reset(token)
    return observed


class AnswerStreamingResponse(StreamingResponse):
    """Close suspended generators even when sending to a client fails."""
    async def stream_response(self, send):
        async def observed_send(message):
            try:
                await send(message)
            except (OSError, asyncio.CancelledError):
                observation = _answer.get()
                if observation is not None and observation["outcome"] != "error":
                    observation["outcome"] = "cancelled"
                raise
        async with aclosing(self.body_iterator):
            await super().stream_response(observed_send)
