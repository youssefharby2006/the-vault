from langgraph.graph import END, START, StateGraph

from claude.interface import ClaudeClient
from claude.service import ClaudeService
from generation.service import GenerationService
from orchestration.nodes.internal_search import InternalSearchNode
from orchestration.nodes.plan import PlanNode
from orchestration.nodes.evaluate_internal import EvaluateInternalNode
from orchestration.nodes.collect_missing import CollectMissingNode
from orchestration.nodes.external_search import ExternalSearchNode
from sanitize.interface import Detector
from orchestration.nodes.final_stream import FinalStreamNode
from orchestration.state import VaultState
from tools.vault_search import VaultSearch
from tools.external_search import ExternalSearch
from orchestration.nodes.review_external import ReviewExternalNode
from orchestration.nodes.read_attachments import ReadAttachmentsNode
from orchestration.nodes.local_search import LocalSearchNode
from orchestration.nodes.local_answer import LocalAnswerNode
from orchestration.commands import LOCAL_SOURCES
from orchestration.nodes.divide_questions import DivideQuestionsNode
from orchestration.nodes.answer_from_attachments import AnswerFromAttachmentsNode
from attachments.route import AttachmentRoute

def route_evaluation(state: VaultState) -> str:
    if state["missing_information"]:
        return "needs_external"

    return "sufficient"


def route_source(state: VaultState) -> str:
    """Which path a question takes, decided by the command it was typed with.

    Everything from ClickUp stays on this machine: no planner, no evaluator,
    no web fallback. `/attachment` opens files; `/comments` and `/clickup`
    retrieve; both end at the local writer. Anything else is the corpus path.
    """
    source = state.get("source") or "documents"
    if source == "attachments":
        return "attachments"
    if source in LOCAL_SOURCES:
        return "local"
    return "plan"


def     build_graph(
    claude_service: ClaudeService,
    vault_search: VaultSearch,
    external_search: ExternalSearch,
    generation_service: GenerationService,
    attachments: AttachmentRoute | None = None,
    local_generation_service: GenerationService | None = None,
    question_split_client: ClaudeClient | None = None,
    question_split_detector: Detector | None = None,
):
    """The answer path, and only the answer path.

    Indexing the pages behind an external answer used to be the last node
    here. It was in the wrong place: the reader's question is answered once
    the answer is written, and a fetch, an embed and a database write after
    that are work nobody is waiting for. Ending the graph at the answer is
    what lets the caller say "finished" when the answer is finished, and lets
    the indexing outlive the request that found the pages.

    See `_index_external_pages` in api.py for where it went.
    """

    plan_node = PlanNode(claude_service=claude_service)

    internal_search_node = InternalSearchNode(vault_search=vault_search)

    evaluate_internal_node = EvaluateInternalNode(claude_service=claude_service)

    collect_missing_node = CollectMissingNode()

    external_search_node = ExternalSearchNode(external_search=external_search)

    external_review_node = ReviewExternalNode(claude_service=claude_service)

    final_stream_node = FinalStreamNode(generation_service=generation_service)

    # The `/attachment` route. Always present so the command never falls
    # through to the corpus: with no route configured the read node says so
    # and the answer node reports it, which beats answering from the wrong
    # place and looking like it worked.
    read_attachments_node = ReadAttachmentsNode(attachments)
    answer_from_attachments_node = AnswerFromAttachmentsNode(
        attachments.generation_service if attachments is not None else None
    )

    # The local path: retrieval straight into the writer that
    # LOCAL_GENERATION_BACKEND picks, falling back to the shared one when none
    # is passed. That is Claude by default since 2026-09-11, behind the
    # sanitization gate; `ollama` keeps it on this machine. Never the planner,
    # evaluator, web fallback or expansion.
    # One answer per question, like `/attachment`, on one source list.
    # Every command's questions are split, word for word, before anything is
    # retrieved or opened, when the caller gives a client to do it with, and
    # sanitized first when it gives a detector.
    divide_questions_node = DivideQuestionsNode(
        question_split_client, detector=question_split_detector
    )
    local_search_node = LocalSearchNode(vault_search=vault_search)
    local_answer_node = LocalAnswerNode(
        generation_service=local_generation_service or generation_service
    )

    graph = StateGraph(VaultState)

    graph.add_node("plan", plan_node.run)
    graph.add_node("internal_search", internal_search_node.run)
    graph.add_node("evaluate_internal", evaluate_internal_node.run)
    graph.add_node("collect_missing", collect_missing_node.run)
    graph.add_node("external_search", external_search_node.run)
    graph.add_node("external_review", external_review_node.run)
    graph.add_node("final_stream", final_stream_node.run)
    graph.add_node("read_attachments", read_attachments_node.run)
    graph.add_node("answer_from_attachments", answer_from_attachments_node.run)
    graph.add_node("local_search", local_search_node.run)
    graph.add_node("local_answer", local_answer_node.run)
    graph.add_node("divide_questions", divide_questions_node.run)

    # Decided by the command the person typed, never by a model (FR-16). The
    # commands pass through the planner for one thing only, dividing their
    # questions, and only while their writer is Claude anyway (the question
    # is not redacted; with the writer on Ollama the node does nothing).
    graph.add_conditional_edges(
        START,
        route_source,
        {
            "plan": "plan",
            "attachments": "divide_questions",
            "local": "divide_questions",
        },
    )
    graph.add_conditional_edges(
        "divide_questions",
        route_source,
        {
            "attachments": "read_attachments",
            "local": "local_search",
        },
    )
    graph.add_edge("read_attachments", "answer_from_attachments")
    graph.add_edge("answer_from_attachments", END)
    graph.add_edge("local_search", "local_answer")
    graph.add_edge("local_answer", END)
    graph.add_edge("plan", "internal_search")
    graph.add_edge("internal_search", "evaluate_internal")
    graph.add_edge("evaluate_internal", "collect_missing")
    graph.add_conditional_edges(
        "collect_missing",
        route_evaluation,
        {
            "sufficient": "final_stream",
            "needs_external": "external_search"
        }
    )
    graph.add_edge("external_search", "external_review")

    graph.add_edge("external_review", "final_stream")
    graph.add_edge("final_stream", END)

    return graph.compile()
