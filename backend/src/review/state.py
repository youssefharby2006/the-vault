from __future__ import annotations

from typing import TypedDict
from sanitize.registry import EntityRegistry
from review.model import (
    DocumentAnalysis,
    DocumentFailure,
    ReviewDocument,
    DocumentReview,
    CrossDocumentReview,
    ReviewSynthesis,
    )

from review.research.service import ResearchResult

class ReviewState(TypedDict, total=False):

    documents: list[ReviewDocument]
    failures: list[DocumentFailure]
    analyses: list[DocumentAnalysis]

    entity_registry: EntityRegistry

    research_results: list[ResearchResult]    

    document_reviews: list[DocumentReview]

    cross_document_review: CrossDocumentReview
    research_passes: int
    
    cross_document_error: str

    final_review: str

    # The structured top of the review: summary, verdict, checklist.
    review_synthesis: ReviewSynthesis
