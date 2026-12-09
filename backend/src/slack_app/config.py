"""Environment configuration for the Slack app."""

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    slack_bot_token: str
    slack_app_token: str
    slash_command: str
    vault_api_url: str
    request_timeout_seconds: float
    max_concurrent: int
    log_level: str
    alert_webhook: str = field(default="", repr=False)
    service_token: str = field(default="", repr=False)


def _positive_number(name: str, default: str) -> float:
    value = float(os.environ.get(name, default))
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero.")
    return value


def load_settings() -> Settings:
    """Read settings from the process environment. Fails loudly on a bad value."""
    bot_token = os.environ.get("SLACK_BOT_TOKEN", "").strip()
    app_token = os.environ.get("SLACK_APP_TOKEN", "").strip()
    if not bot_token or not app_token:
        raise ValueError("SLACK_BOT_TOKEN and SLACK_APP_TOKEN must both be set.")

    slash_command = os.environ.get("SLACK_SLASH_COMMAND", "/vault").strip()
    if not slash_command.startswith("/"):
        raise ValueError("SLACK_SLASH_COMMAND must start with '/'.")

    token_path = os.environ.get("VAULT_SERVICE_TOKEN_FILE", "").strip()
    if not token_path:
        raise ValueError("VAULT_SERVICE_TOKEN_FILE must be set.")
    try:
        service_token = Path(token_path).read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        raise ValueError("The service token file could not be read.") from None
    if not 32 <= len(service_token) <= 256:
        raise ValueError("The service token file is invalid.")

    return Settings(
        slack_bot_token=bot_token,
        slack_app_token=app_token,
        slash_command=slash_command,
        vault_api_url=os.environ.get("VAULT_API_URL", "http://127.0.0.1:8000").rstrip("/"),
        request_timeout_seconds=_positive_number("VAULT_REQUEST_TIMEOUT_SECONDS", "180"),
        max_concurrent=int(_positive_number("VAULT_MAX_CONCURRENT", "2")),
        log_level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        alert_webhook=os.environ.get("VAULT_ALERT_WEBHOOK", "").strip(),
        service_token=service_token,
    )
