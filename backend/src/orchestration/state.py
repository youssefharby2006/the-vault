import operator
from typing import Annotated, Any, TypedDict, Literal
from retrieve.model import RetrievedChunk
from claude.model import ClaudeEvaluation
from tools.model import ExternalSearchResponse
from claude.model import ReviewedExternalEvidence
from LLM.model import Evidence
from documents.model import ParsedDocument

class HistoryMessage(TypedDict):
    role: Literal["user", "assistant"]
    content: str

class VaultState(TypedDict, total=False):
    question: str
    response_profile: Literal["default", "slack"]
    # Which corpus this question reads. Set once, in the API, from the command
    # the person typed. The graph carries it; nothing in the graph changes it.
    source: Literal[
        "documents", "comments", "clickup", "docs", "notion", "attachments"
    ]
    # `/clickup <task>` or `/notion <page>`: narrow retrieval to one task's
    # or one page's documents. A ClickUp task id, or a Notion page id.
    task_id: str
    history: list[HistoryMessage]
    contextualized_question: str
    planned_queries: list[str]

    document: ParsedDocument
    document_requests: list[str]
    document_evidence: list[str]
    
    internal_results: list[list[RetrievedChunk]]
    evaluations: list[ClaudeEvaluation]
    missing_information: list[str]
    
    external_results: list[ExternalSearchResponse]
    external_reviews: list[ReviewedExternalEvidence]

    evidence: Annotated[list[Evidence], operator.add]

    external_ingested_count: int
    sources: list[dict[str, object]]
    final_answer: str

    # The `/attachment` route. `attachments` is the resolved references, as
    # plain dicts (attachments.model.Reference.as_state), decided in the API
    # before the graph runs.
    attachments: list[dict[str, Any]]
    attachment_failures: list[dict[str, str]]
    # Attachments read only up to the reading ceiling, with how much was read
    # and how much there was. The answer says so, per file.
    attachment_partials: list[dict[str, Any]]
    # Questions where some of a file's windows could not be read and the rest
    # were. The answer says so, per file and question.
    attachment_unread_windows: list[dict[str, Any]]
    attachments_read: int
    # Several questions in one command, one answer each. `evidence` stays the
    # union so the log and the origin summary see everything; this is the
    # same evidence split by the question it was extracted for.
    queries: list[str]
    evidence_by_query: list[list[Evidence]]
    # A question that cannot be carried out as asked, keyed by its text, with
    # the sentence that answers it instead. Nothing retrieves or reads for it;
    # the rest of the message is answered as usual.
    refusals: dict[str, str]


def queries_of(state: VaultState) -> list[str]:
    """The questions to answer: `queries` when it has any, else the one `question`.

    One definition, because the answer node lines its answers up with
    `evidence_by_query` only as long as every node that feeds it agrees on this.
    """
    queries = [q for q in (state.get("queries") or []) if isinstance(q, str) and q.strip()]
    return queries or [state.get("question", "")]
