"""The review workflow.

Its own graph and its own state, sharing everything underneath: the same Claude
client, the same document parser, the same generation service and the same
streaming transport as the answer path.

    analyze_documents  understand each document, sanitized, one Claude call each
    research_needs     settle what a document could not, internally then publicly
    review_documents   findings per document, grounded in that evidence
    cross_review       compare documents against each other
    cross_research     one bounded pass over questions the comparison raised
    final_review       organise every grounded finding, restore names, stream

Parsing is not a node. It happens in the intake layer before the graph starts,
so an unreadable upload is an HTTP status code rather than an error buried in a
stream that has already been opened.

The loop between cross_review and cross_research runs at most once. `route`
stops on `research_passes`, and cross_research sets it, so a comparison that
keeps finding new questions cannot spin.
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from generation.service import GenerationService
from review.nodes.analyze_documents import AnalyzeDocumentsNode
from review.nodes.final_review_stream import FinalReviewStreamNode
from review.service import ReviewService
from review.state import ReviewState
from LLM.interface import ModelServer
from review.nodes.research_needs import ResearchNeedsNode
from review.research.service import ResearchService
from review.nodes.review_documents import ReviewDocumentsNode
from review.nodes.cross_document_review import CrossDocumentReviewNode
from review.nodes.cross_research import CrossNeedsResearch

def route(state: ReviewState) -> str:
    cross_review = state.get("cross_document_review")

    if cross_review is None:
        return "finish"

    if state.get("research_passes", 0) >= 1:
        return "finish"

    has_researchable_needs = any(
        need.research_query is not None
        for need in cross_review.new_information_needs
    )

    if has_researchable_needs:
        return "research"

    return "finish"

def build_review_graph(
    review_service: ReviewService,
    generation_service: GenerationService,
    sanitizer_model_server: ModelServer,
    research_service: ResearchService
):

    analyze_node = AnalyzeDocumentsNode(review_service=review_service, sanitizer_model_server=sanitizer_model_server)
    research_node = ResearchNeedsNode(research_service=research_service)
    review_documents_node = ReviewDocumentsNode(review_service=review_service)
    final_review_node = FinalReviewStreamNode(generation_service=generation_service)
    cross_review_node = CrossDocumentReviewNode(review_service=review_service)
    cross_research_node = CrossNeedsResearch(research_service=research_service)

    graph = StateGraph(ReviewState)

    graph.add_node("analyze_documents", analyze_node.run)
    graph.add_node("research_needs", research_node.run)
    graph.add_node("final_review", final_review_node.run)
    graph.add_node("review_documents", review_documents_node.run)
    graph.add_node("cross_review", cross_review_node.run)
    graph.add_node("cross_research", cross_research_node.run)

    graph.add_edge(START, "analyze_documents")
    graph.add_edge("analyze_documents", "research_needs")
    graph.add_edge("research_needs", "review_documents")
    graph.add_edge("review_documents", "cross_review")
    graph.add_conditional_edges(
        "cross_review",
        route,
        {
            "research": "cross_research",
            "finish": "final_review",
        },
    )
    graph.add_edge("cross_research", "cross_review")
    graph.add_edge("final_review", END)

    return graph.compile()
