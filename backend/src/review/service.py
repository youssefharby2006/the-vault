from __future__ import annotations

from claude.interface import ClaudeClient
from claude.model import ClaudeRequest
from config import CLAUDE_TIMEOUT_SECONDS
from review.model import DocumentAnalysis, ReviewDocument, DocumentReview, CrossDocumentReview
from review.parser import ReviewParser
from review.research.service import ResearchResult
from review.prompts import build_document_review_prompt, build_cross_document_review_prompt

PARSE_ATTEMPTS = 2


class ReviewService:
    def __init__(self, client: ClaudeClient, parser: ReviewParser | None = None):
        self._client = client
        self._parser = parser or ReviewParser()

    async def analyze_document(
        self,
        document: ReviewDocument,
        *,
        prompt:str
    ) -> DocumentAnalysis:
        analysis_prompt = prompt

        
        request = ClaudeRequest(
            analysis_prompt,
            "document_analysis",
            CLAUDE_TIMEOUT_SECONDS,
        )

        for attempt in range(PARSE_ATTEMPTS):
            response = await self._client.run(request)

            if not response.success:
                raise RuntimeError(
                    response.error or "Claude document analysis failed."
                )

            try:
                return self._parser.parse_document_analysis(
                    text=response.text,
                    document=document,
                )
            except ValueError:
                if attempt == PARSE_ATTEMPTS - 1:
                    raise

        raise RuntimeError(
            "Claude document analysis retry loop exited unexpectedly."
        )

    async def review_document(
        self,
        analysis: DocumentAnalysis,
        research_results: list[ResearchResult],
    ) -> DocumentReview:
        prompt = build_document_review_prompt(analysis, research_results)

        request = ClaudeRequest(
            prompt,
            "document_review",
            CLAUDE_TIMEOUT_SECONDS,
        )

        for attempt in range(2):
            response = await self._client.run(request)

            if not response.success:
                raise RuntimeError(
                    response.error or "Claude document review failed"
                )

            try:
                return self._parser.parse_document_review(
                    response.text,
                    analysis,
                    research_results,
                )
            except ValueError:
                if attempt == 1:
                    raise

        raise RuntimeError("Document review failed")
    
    async def review_across_documents(
        self,
        analyses: list[DocumentAnalysis],
        document_reviews: list[DocumentReview],
        research_results: list[ResearchResult]
    ) -> CrossDocumentReview:
        prompt = build_cross_document_review_prompt(
            analyses,
            document_reviews,
            research_results
        )

        request = ClaudeRequest(
            prompt,
            "cross_document_review",
            CLAUDE_TIMEOUT_SECONDS,
        )

        for attempt in range(2):
            response = await self._client.run(request)

            if not response.success:
                raise RuntimeError(
                    response.error or "Claude cross-document review failed"
                )

            try:
                return self._parser.parse_cross_document_review(
                    response.text,
                    analyses,
                    research_results
                )
            except ValueError:
                if attempt == 1:
                    raise

        raise RuntimeError("Cross-document review failed")