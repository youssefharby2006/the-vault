from dataclasses import dataclass, field
from typing import Any


@dataclass
class ClaudeRequest:
    prompt: str
    task_type: str
    timeout_seconds: float | None = None


@dataclass
class ClaudeResponse:
    text: str
    structured_data: dict[str, Any] | None = None
    duration_seconds: float | None = None
    success: bool = True
    error: str | None = None

@dataclass
class ClaudePlan:
    contextualized_question: str
    document_requests: list[str] = field(default_factory=list)
    document_evidence: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)

@dataclass
class ClaudeEvaluation:
    query: str
    usable_chunk_indices: list[int]
    missing_information: list[str]

@dataclass
class ReviewedExternalEvidence:
    url: str
    title: str
    relevant_evidence: str