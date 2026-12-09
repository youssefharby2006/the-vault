"""Claude never sees a client's names, and the reader always does.

No model and no network: the detector and the inner server are fakes, so
these hold on a machine without the GLiNER weights.
"""

from __future__ import annotations

from LLM.model import GenerationRequest, GenerationResponse, Message
from LLM.sanitizing_server import NOT_SENT, GuardedDetector, SanitizingServer
from sanitize.model import Entity, SanitizationFailure


class NamesDetector:
    def __init__(self, *names: str):
        self.names = names

    def detect(self, text: str) -> list[Entity]:
        return [Entity(text=n, kind="client", source="ner") for n in self.names if n in text]


class BrokenDetector:
    def detect(self, text: str) -> list[Entity]:
        raise SanitizationFailure(reason="the NER detector could not load")


class RecordingServer:
    """Answers with whatever placeholders it was sent, so restore is visible."""

    def __init__(self, pieces: list[str] | None = None):
        self.sent: list[str] = []
        self.pieces = pieces

    def _remember(self, request: GenerationRequest) -> str:
        text = "\n".join(m.content for m in request.messages)
        self.sent.append(text)
        return text

    def generate(self, request):
        text = self._remember(request)
        return GenerationResponse(text=f"About: {text}", model="fake",
                                  input_tokens=0, output_tokens=0, finish_reason="stop")

    def stream(self, request):
        self._remember(request)
        yield from self.pieces or []

    def health(self):
        return True


def request(*contents: str) -> GenerationRequest:
    return GenerationRequest([Message(role="user", content=c) for c in contents])


def test_the_name_never_reaches_the_inner_server_and_comes_back_in_the_answer():
    inner = RecordingServer()
    server = SanitizingServer(inner, NamesDetector("Acme Dental"))

    answer = server.generate(request("Acme Dental wants the migration by June."))

    assert "Acme Dental" not in inner.sent[0]
    assert "[[CLIENT_1]]" in inner.sent[0]
    assert "Acme Dental wants the migration" in answer.text
    assert "[[CLIENT_1]]" not in answer.text


def test_one_name_gets_one_placeholder_across_every_message():
    inner = RecordingServer()
    server = SanitizingServer(inner, NamesDetector("Acme Dental"))

    server.generate(request("Task for Acme Dental.", "What did Acme Dental ask for?"))

    assert inner.sent[0].count("[[CLIENT_1]]") == 2


def test_a_placeholder_split_across_stream_pieces_is_restored_whole():
    inner = RecordingServer(pieces=["The client [[CLI", "ENT_1]] signed", " off."])
    server = SanitizingServer(inner, NamesDetector("Acme Dental"))

    streamed = "".join(server.stream(request("Acme Dental signed off.")))

    assert streamed == "The client Acme Dental signed off."


def test_a_prompt_that_cannot_be_sanitized_is_not_sent_when_streaming():
    inner = RecordingServer(pieces=["should never be produced"])
    server = SanitizingServer(inner, BrokenDetector())

    streamed = "".join(server.stream(request("Acme Dental task text")))

    assert streamed == NOT_SENT
    assert inner.sent == []


def test_a_prompt_that_cannot_be_sanitized_is_not_sent_when_generating():
    inner = RecordingServer()
    server = SanitizingServer(inner, BrokenDetector())

    try:
        server.generate(request("Acme Dental task text"))
    except SanitizationFailure:
        pass
    else:
        raise AssertionError("an unsanitizable prompt was answered")

    assert inner.sent == []


def request_with_system(system: str, user: str) -> GenerationRequest:
    return GenerationRequest([Message("system", system), Message("user", user)])


class SystemAwareServer(RecordingServer):
    """Records each message separately."""

    def generate(self, request):
        self.messages = [(m.role, m.content) for m in request.messages]
        return super().generate(request)


def test_the_system_message_is_not_redacted_and_explains_the_placeholders():
    inner = SystemAwareServer()
    server = SanitizingServer(inner, NamesDetector("The Vault", "Acme Dental"))

    server.generate(request_with_system("You are The Vault.", "Acme Dental asked."))

    system = inner.messages[0][1]
    assert system.startswith("You are The Vault.")
    assert "placeholder" in system
    assert "Acme Dental" not in inner.messages[1][1]


def test_a_note_is_added_when_there_is_no_system_message():
    inner = SystemAwareServer()
    SanitizingServer(inner, NamesDetector()).generate(request("hello"))
    assert inner.messages[0][0] == "system"


def test_an_invisible_character_inside_a_name_does_not_hide_it():
    inner = RecordingServer()
    server = SanitizingServer(inner, NamesDetector("Tellurian", "Brightwater"))

    server.generate(request("The Tell​urian team and Ｂｒｉｇｈｔｗａｔｅｒ renewed."))

    assert "Tell" not in inner.sent[0].split("placeholder")[-1]
    assert "urian" not in inner.sent[0]
    assert "Brightwater" not in inner.sent[0]


def test_a_literal_placeholder_is_never_restored_as_a_real_name():
    inner = RecordingServer()
    server = SanitizingServer(inner, NamesDetector("Corvanta Labs"))
    text = "Use [[CLIENT_1]] as the merge tag in the Corvanta Labs emails."

    answer = server.generate(request(text))

    assert "⟦1⟧" in inner.sent[0]
    assert "CLIENT_1]] as the merge" not in inner.sent[0]
    assert "Corvanta Labs" not in inner.sent[0]
    assert answer.text.endswith(text)


def test_an_escaped_literal_split_across_stream_pieces_comes_back_whole():
    inner = RecordingServer(pieces=["Use ⟦", "1⟧ as the tag."])
    streamed = "".join(SanitizingServer(inner, NamesDetector()).stream(request("[[CLIENT_1]]")))
    assert streamed == "Use [[CLIENT_1]] as the tag."


def test_digit_runs_web_addresses_and_mentions_are_replaced_and_restored():
    inner = RecordingServer()
    server = SanitizingServer(inner, NamesDetector())
    text = (
        "Call 050 123 4567, portal HubID48291034, IBAN AE070331234567890123456, "
        "site www.marrowfield-dental.co.uk, @marisol.ventana to approve. "
        "Deadline 2026-09-30, budget 85,000, see hubspot.com."
    )

    answer = server.generate(request(text))

    sent = inner.sent[0]
    for secret in ("050 123 4567", "48291034", "0331234567890123456",
                   "marrowfield-dental.co.uk", "@marisol.ventana"):
        assert secret not in sent, secret
    for kept in ("2026-09-30", "85,000", "hubspot.com"):
        assert kept in sent, kept
    assert answer.text.endswith(text)


def test_any_detector_error_refuses_instead_of_crashing():
    class Crashing:
        def detect(self, text):
            raise RuntimeError("torch fell over")

    inner = RecordingServer(pieces=["never"])
    server = SanitizingServer(inner, GuardedDetector(Crashing()))

    assert "".join(server.stream(request("Acme Dental"))) == NOT_SENT
    assert inner.sent == []


def test_the_guard_loads_once_and_caps_concurrent_detection():
    import threading
    import time

    state = {"now": 0, "peak": 0, "first_alone": True}
    lock = threading.Lock()

    class Slow:
        def detect(self, text):
            cold = not guard._warm
            with lock:
                state["now"] += 1
                state["peak"] = max(state["peak"], state["now"])
                if cold and state["now"] > 1:
                    # The call that loads the model shared it with another.
                    state["first_alone"] = False
            time.sleep(0.05)
            with lock:
                state["now"] -= 1
            return []

    guard = GuardedDetector(Slow(), limit=2)
    threads = [threading.Thread(target=guard.detect, args=("x",)) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert state["peak"] <= 2
    assert state["first_alone"]


def test_a_request_keeps_its_settings():
    seen = {}

    class Inner(RecordingServer):
        def generate(self, request):
            seen.update(max_tokens=request.max_tokens, temperature=request.temperature,
                        think=request.think)
            return super().generate(request)

    server = SanitizingServer(Inner(), NamesDetector())
    server.generate(GenerationRequest([Message("user", "x")], max_tokens=77,
                                      temperature=0.0, think=False))

    assert seen == {"max_tokens": 77, "temperature": 0.0, "think": False}
