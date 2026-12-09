import os
import time
import httpx
import json
from LLM.model import GenerationRequest, GenerationResponse
from collections.abc import Iterator

from timing import elapsed_ms, log_timing

class OllamaServer:
    def __init__(self, model: str, base_url: str | None = None):
        self.model = model
        self.base_url = (base_url or os.environ.get("OLLAMA_HOST", "http://localhost:11434")).rstrip("/")
        self._timeout = httpx.Timeout(connect=120.0, read=1000.0, write=1000.0, pool=1000.0)

    def generate(self, request: GenerationRequest) -> GenerationResponse:
        messages = [
            {"role": message.role, "content": message.content}
            for message in request.messages
        ]

        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": request.temperature,
                "num_predict": request.max_tokens,
                "seed": request.seed
            }
        }

        # Only sent when the caller asked, so a model without a thinking mode
        # and every existing call are both unaffected.
        if request.think is not None:
            payload["think"] = request.think

        # Generation on this machine is CPU-bound and measured in tens of
        # seconds, so it is the first thing to look at in any slow request.
        # Prompt size is reported as a character count because the prompt
        # itself is document text.
        started = time.perf_counter()
        prompt_chars = sum(len(message.content) for message in request.messages)

        try:
            timeout = float(os.environ.get("OLLAMA_REQUEST_TIMEOUT_SECONDS", "120"))
            response = httpx.post(
                f"{self.base_url}/api/chat",
                json=payload,
                timeout=timeout
            )
            response.raise_for_status()

        except httpx.HTTPStatusError as err:
            self._report(
                "generate", started, prompt_chars, "error", type(err).__name__
            )
            raise RuntimeError(
                f"Ollama returned {err.response.status_code}:"
                f"{err.response.text}"
            ) from err

        except httpx.RequestError as err:
            # Naming the class matters: a read timeout while Ollama loads a
            # model onto the GPU and a genuinely unreachable server both land
            # here, and "failed to connect" sent the reader looking for a
            # network problem that did not exist.
            self._report(
                "generate", started, prompt_chars, "error", type(err).__name__
            )
            raise RuntimeError(
                f"Ollama request failed ({type(err).__name__}): {err}"
            ) from err

        data = response.json()

        # Token counts turn a duration into a rate. Three tokens a second says
        # the model is on the CPU; thirty says it is not, and that single
        # number explains more slow reviews than any other field here.
        self._report(
            "generate",
            started,
            prompt_chars,
            "ok",
            None,
            input_tokens=data.get("prompt_eval_count"),
            output_tokens=data.get("eval_count"),
            finish=data.get("done_reason"),
        )

        return GenerationResponse(
            text=data["message"]["content"],
            model=data["model"],
            input_tokens=data.get("prompt_eval_count"),
            output_tokens=data.get("eval_count"),
            finish_reason=data.get("done_reason")
        )

    def stream(self, request: GenerationRequest) -> Iterator[str]:
            messages = [
                {"role": message.role, "content": message.content}
                for message in request.messages
            ]
    
            payload = {
                "model": self.model,
                "messages": messages,
                "stream": True,
                "options": {
                    "temperature": request.temperature,
                    "num_predict": request.max_tokens,
                    "seed": request.seed
                }
            }

            started = time.perf_counter()
            prompt_chars = sum(
                len(message.content) for message in request.messages
            )
            ttft_ms: int | None = None
            emitted = 0
            status = "ok"
            error: str | None = None

            try:
                timeout = float(os.environ.get("OLLAMA_REQUEST_TIMEOUT_SECONDS", "120"))
                with httpx.stream(
                    "POST",
                    f"{self.base_url}/api/chat",
                    json=payload,
                    timeout=timeout
                ) as response:
                    response.raise_for_status()

                    for line in response.iter_lines():
                        if line:
                            data = json.loads(line)

                            if "error" in data:
                                raise RuntimeError(f"Ollama streaming error: {data['error']}")

                            content = data.get("message", {}).get("content", "")

                            if content:
                                # Time to first token separates a model that is
                                # loading from one that is generating slowly.
                                # They look identical from the outside and need
                                # completely different fixes.
                                if ttft_ms is None:
                                    ttft_ms = elapsed_ms(started)

                                emitted += len(content)
                                yield content

            except httpx.HTTPStatusError as err:
                status, error = "error", type(err).__name__
                raise RuntimeError(
                    f"Ollama returned {err.response.status_code}:"
                    f"{err.response.text}"
                ) from err

            except httpx.RequestError as err:
                status, error = "error", type(err).__name__
                raise RuntimeError("Failed to connect to Ollama server") from err
            except BaseException as err:
                # Includes GeneratorExit, which is what a browser disconnect
                # looks like from inside a generator. An abandoned stream is
                # worth a line too: it is the difference between a model that
                # was slow and a reader who stopped waiting.
                status = "cancelled" if isinstance(err, GeneratorExit) else "error"
                error = type(err).__name__
                raise
            finally:
                self._report(
                    "stream",
                    started,
                    prompt_chars,
                    status,
                    error,
                    chars=emitted,
                    **({"ttft_ms": ttft_ms} if ttft_ms is not None else {}),
                )

    def _report(
        self,
        mode: str,
        started: float,
        prompt_chars: int,
        status: str,
        error: str | None,
        **extra: object,
    ) -> None:
        """One line per call to the local model.

        The prompt is counted, never quoted. On this deployment it is either a
        client document or a consultant's question, and neither belongs in a
        log file.
        """
        log_timing(
            "llm_call",
            backend="ollama",
            model=self.model,
            mode=mode,
            prompt_chars=prompt_chars,
            **extra,
            total_ms=elapsed_ms(started),
            status=status,
            **({"error": error} if error else {}),
        )

    def health(self) -> bool:
        try:
            response = httpx.get(
                f"{self.base_url}/api/tags", 
                timeout=5
            )
            return response.is_success
        except httpx.HTTPError:
            return False
