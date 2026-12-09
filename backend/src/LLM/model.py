from dataclasses import dataclass
from typing import Literal
@dataclass
class Message:
    role: str
    content: str

class GenerationRequest:
    def __init__(self, messages: list[Message], max_tokens: int = 1024, seed: int | None = 42, temperature: float = 0.2, think: bool | None = None):
        #max tokens to be determined
        self.messages = messages
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.seed = seed
        # Reasoning models spend tokens thinking before they answer, and
        # that thinking comes out of the same budget as the answer. A
        # caller that needs structured output can set this False so the
        # whole budget goes to the JSON. None leaves the model's default
        # alone, so nothing that does not ask for it changes.
        self.think = think
        #42 seed Start the random process from the same point each time
        #none seed  increase randomness for same prompt

@dataclass
class GenerationResponse:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    finish_reason: str

@dataclass
class Evidence:
    source: Literal["internal", "external", "document"]
    title: str
    url: str | None
    text: str
    source_pipeline: str | None = None
