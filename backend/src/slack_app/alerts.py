"""Best-effort incident alerts, independent of the API health monitor."""

import asyncio
import logging

import aiohttp

from .config import Settings

logger = logging.getLogger("vault.slack")


async def report_failure(
    settings: Settings,
    *,
    kind: str,
    user_id: str,
    error: str,
    elapsed_seconds: float,
) -> None:
    # Do not include question text, response URLs, tokens or exception messages.
    detail = (
        f"kind={kind} user={user_id} error={error} "
        f"elapsed_seconds={elapsed_seconds:.1f} "
        f"read_timeout_seconds={settings.request_timeout_seconds:g}"
    )
    logger.error("Slack request failed %s", detail)
    if not settings.alert_webhook:
        return

    # A webhook can be configured for any channel. Keep technical diagnostics
    # in the journal even if the operator accidentally selects a user channel.
    message = "The Vault is having trouble completing requests. Please try again shortly."
    try:
        # Bound the entire attempt, including connection establishment. Alert
        # delivery must not turn an API failure into another long user wait.
        async with asyncio.timeout(5):
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as client:
                async with client.post(
                    settings.alert_webhook,
                    json={"text": message},
                    allow_redirects=False,
                ) as response:
                    if response.status != 200:
                        logger.error("Slack incident alert delivery failed status=%d", response.status)
    except Exception as exc:
        # Logging the exception itself could expose the secret webhook URL.
        logger.error("Slack incident alert delivery failed error=%s", type(exc).__name__)
