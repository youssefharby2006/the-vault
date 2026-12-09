"""The writer's token budget: configurable, never the request's 1,024."""

from generation import service as generation_service
from generation.service import GenerationService
from LLM.model import Evidence


class Recorder:
    def __init__(self):
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        from LLM.model import GenerationResponse
        return GenerationResponse(text="", model="m", input_tokens=0, output_tokens=0, finish_reason="stop")

    def stream(self, request):
        self.requests.append(request)
        yield ""

    def health(self):
        return True


def test_the_default_budget_is_the_configured_one(monkeypatch):
    monkeypatch.setattr(generation_service, "MAX_TOKENS", 4096)
    server = Recorder()
    list(GenerationService(server).stream_answer("q", [Evidence(source="internal", title="t", url=None, text="x")]))
    GenerationService(server).answer("q", [])
    assert [r.max_tokens for r in server.requests] == [4096, 4096]


def test_zero_means_no_ceiling_and_a_caller_can_override(monkeypatch):
    monkeypatch.setattr(generation_service, "MAX_TOKENS", 0)
    server = Recorder()
    list(GenerationService(server).stream_answer("q", []))
    list(GenerationService(server).stream_answer("q", [], max_tokens=512))
    assert [r.max_tokens for r in server.requests] == [-1, 512]
