from dataclasses import dataclass

@dataclass
class VaultSearchRequest:
    query: str
    top_k: int = 5
    # Which corpus to read: "documents" for the indexed knowledge, "comments"
    # for what people said on the tasks and pages, "clickup" for the task
    # documents, "notion" for the pages. A fixed choice made before the graph
    # runs, never something a model decides mid-answer (FR-16).
    source: str = "documents"
    # Narrow to one ClickUp task's documents, or one Notion page's: a ClickUp
    # task id, or a Notion page id (32 hex digits). Only the local corpora
    # use it.
    task_id: str | None = None

@dataclass
class ExternalEvidence:
    id: str
    text: str
    source_type: str
    title: str | None
    url: str | None


@dataclass
class ExternalSearchResponse:
    query: str
    results: list[ExternalEvidence]
