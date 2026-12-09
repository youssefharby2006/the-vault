import asyncio
import shutil
import subprocess
import time
from collections.abc import Iterator

from claude.interface import ClaudeClient
from claude.model import ClaudeRequest
from config import CLAUDE_COMMAND, CLAUDE_TIMEOUT_SECONDS
from LLM.model import GenerationRequest, GenerationResponse

# How long a passed login check stands before it is repeated. The check
# starts the CLI, which takes seconds on a small VM, and /api/health is
# called by the health timer, by every Slack status request and, thirty
# times in a row, by the deploy script's readiness gate. A failed check is
# never cached: a fresh login should show at once.
HEALTH_CACHE_SECONDS = 60.0


class ClaudeGeneration:
    def __init__(self, client: ClaudeClient):
        self._client = client
        self._healthy_until = 0.0

    def generate(self, request: GenerationRequest) -> GenerationResponse:
        response = asyncio.run(
            self._client.run(
                ClaudeRequest(
                    prompt=self._build_prompt(request),
                    task_type="generation",
                    timeout_seconds=CLAUDE_TIMEOUT_SECONDS,
                )
            )
        )

        if not response.success:
            raise RuntimeError(response.error or "Claude generation failed.")

        return GenerationResponse(
            text=response.text,
            model="claude-code",
            input_tokens=0,
            output_tokens=0,
            finish_reason="stop",
        )

    def stream(self, request: GenerationRequest) -> Iterator[str]:
        yield from self._client.stream(
            ClaudeRequest(
                prompt=self._build_prompt(request),
                task_type="generation",
                timeout_seconds=CLAUDE_TIMEOUT_SECONDS,
            )
        )

    def health(self) -> bool:
        command = shutil.which(CLAUDE_COMMAND)
        if command is None:
            return False
        if time.monotonic() < self._healthy_until:
            return True

        # Checking only that the executable exists leaves /api/health green
        # after the shared Claude login expires. `auth status` is local and
        # does not spend model tokens, so it is suitable for readiness checks.
        try:
            result = subprocess.run(
                [command, "auth", "status"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        if result.returncode != 0:
            return False
        self._healthy_until = time.monotonic() + HEALTH_CACHE_SECONDS
        return True

    @staticmethod
    def _build_prompt(request: GenerationRequest) -> str:
        return "\n\n".join(
            f"{message.role.upper()}:\n{message.content}"
            for message in request.messages
        )
