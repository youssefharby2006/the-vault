"""The Vault as a Slack slash command.

    /vault how do I set up a workflow?

Flow, fixed and with no branching beyond error handling:

1. Slack delivers the command over the Socket Mode WebSocket.
2. We acknowledge at once with an ephemeral "searching" note, because Slack
   gives up after three seconds.
3. We POST the question to /api/integrations/slack/ask with stream=false and wait for the whole
   answer. The answer is generated exactly as it is for the website.
4. We post the answer and its numbered sources into the channel through the
   command's response URL, which stays valid for thirty minutes.

Run from backend/src:  python -m slack_app.main
"""

import asyncio
import logging
import time

import httpx
from dotenv import load_dotenv
from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp

from .alerts import report_failure
from .config import Settings, load_settings
from .render import build_message
from .vault_client import VaultError, ask, is_ready

logger = logging.getLogger("vault.slack")


def _ephemeral(text: str) -> dict[str, object]:
    return {"response_type": "ephemeral", "text": text}


async def answer_question(question: str, user_id: str, settings: Settings) -> dict[str, object]:
    """Return the respond() arguments for one question.

    Failures become an ephemeral reply and an optional operator alert.
    Task cancellation still propagates during shutdown.
    """
    started_at = time.monotonic()
    try:
        answer = await ask(
            question, settings.vault_api_url, settings.request_timeout_seconds,
            service_token=settings.service_token,
        )
    except httpx.TimeoutException as exc:
        await report_failure(
            settings, kind="api_timeout", user_id=user_id, error=type(exc).__name__,
            elapsed_seconds=time.monotonic() - started_at,
        )
        return _ephemeral("The Vault took too long to answer. Try a narrower question.")
    except httpx.HTTPError as exc:
        await report_failure(
            settings, kind="api_connection", user_id=user_id, error=type(exc).__name__,
            elapsed_seconds=time.monotonic() - started_at,
        )
        return _ephemeral("The Vault is not reachable right now. Please try again shortly.")
    except VaultError as exc:
        if exc.is_invalid_request:
            # The API refused the question and said why, in wording written
            # for the asker: a command Slack does not run, an empty question.
            # Not a failure, so no alert, and the reason goes back to the one
            # person who can act on it. The log carries the code, never the
            # question.
            logger.info("Vault refused user=%s code=%s", user_id, exc.code)
            return _ephemeral(exc.message)
        await report_failure(
            settings, kind="api_response", user_id=user_id, error=type(exc).__name__,
            elapsed_seconds=time.monotonic() - started_at,
        )
        return _ephemeral("The Vault could not answer right now. Please try again shortly.")
    except Exception as exc:
        await report_failure(
            settings, kind="unexpected_error", user_id=user_id, error=type(exc).__name__,
            elapsed_seconds=time.monotonic() - started_at,
        )
        return _ephemeral("The Vault could not answer right now. Please try again shortly.")

    logger.info(
        "Vault answered user=%s sources=%d answer_chars=%d",
        user_id,
        len(answer.sources),
        len(answer.text),
    )
    return build_message(question, answer, user_id)


async def deliver_response(respond, message: dict[str, object], user_id: str, settings: Settings) -> None:
    started_at = time.monotonic()
    try:
        response = await respond(**message)
    except Exception as exc:
        error = type(exc).__name__
    else:
        if response.status_code == 200:
            return
        error = f"HTTP_{response.status_code}"
    await report_failure(
        settings, kind="slack_delivery", user_id=user_id, error=error,
        elapsed_seconds=time.monotonic() - started_at,
    )


async def status_message(settings: Settings) -> dict[str, object]:
    if await is_ready(settings.vault_api_url, service_token=settings.service_token):
        return _ephemeral("The Vault is online and ready to take questions.")
    return _ephemeral("The Vault is temporarily unavailable. Please try again shortly.")


def create_app(settings: Settings) -> AsyncApp:
    app = AsyncApp(token=settings.slack_bot_token)
    # The API serialises generation on its own. This only stops a burst of
    # commands from opening more waiting connections than the API can serve
    # before their read timeout expires.
    gate = asyncio.Semaphore(settings.max_concurrent)

    @app.command(settings.slash_command)
    async def handle_command(ack, command, respond) -> None:
        question = str(command.get("text") or "").strip()
        user_id = str(command.get("user_id") or "unknown")

        if not question:
            await ack(
                text=f"Ask a question, for example `{settings.slash_command} how do I set up a workflow?` "
                f"Or use `{settings.slash_command} status` to check availability."
            )
            return

        if question.casefold() == "status":
            await ack(text="Checking The Vault's availability...")
            message = await status_message(settings)
            await deliver_response(respond, message, user_id, settings)
            return

        await ack(text="Searching the Vault. The answer will appear here once it is ready.")

        async with gate:
            message = await answer_question(question, user_id, settings)

        await deliver_response(respond, message, user_id, settings)

    return app


async def run() -> None:
    load_dotenv()
    settings = load_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    app = create_app(settings)
    logger.info(
        "Starting Slack Socket Mode command=%s vault_api=%s read_timeout_seconds=%s",
        settings.slash_command,
        settings.vault_api_url,
        settings.request_timeout_seconds,
    )
    logger.info("Slack incident alerts enabled=%s", bool(settings.alert_webhook))
    handler = AsyncSocketModeHandler(app, settings.slack_app_token)
    await handler.start_async()


if __name__ == "__main__":
    asyncio.run(run())
