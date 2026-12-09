"""Validate what Claude returns for a review task.

Strict for the same reason ClaudeParser is: a malformed or invented field that
reaches the graph becomes a finding nobody can trace. Every failure raises
ValueError, which the service turns into one retry and then a clean error.

The segment check mirrors parse_evaluation's chunk-index check. A citation
pointing at a segment that does not exist is not a small problem: it is a
finding with a fabricated location, and it is caught here rather than shown.
"""

from __future__ import annotations

import logging

from claude.parser import ClaudeParser
from review.model import (
    ACTION_PRIORITIES,
    READINESS_LEVELS,
    ActionItem,
    DocumentAnalysis,
    ExtractedItem,
    InformationNeed,
    ReviewDocument,
    DocumentReview,
    ReviewFinding,
    ReviewSynthesis,
    CrossDocumentReview,
)

from review.research.service import ResearchResult

log = logging.getLogger(__name__)

ALLOWED_REVIEW_STATUSES = {
    "supported",
    "contradicted",
    "uncertain",
    "issue",
}

ALLOWED_REVIEW_SEVERITIES = {
    "critical",
    "high",
    "medium",
    "low",
    "info",
}

class ReviewParser:
    def __init__(self, base: ClaudeParser | None = None):

        self._base = base or ClaudeParser()

    def parse_document_analysis(
        self,
        text: str,
        document: ReviewDocument,
    ) -> DocumentAnalysis:
        data = self._base.parse_json(text)
        if not isinstance(data, dict):
            raise ValueError("Document review response must be a JSON object.")

        summary = data.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError(
                "Document analysis must contain a non-empty 'summary' string."
            )

        raw_items = data.get("items", [])
        if not isinstance(raw_items, list):
            raise ValueError("'items' must be a list.")

        raw_needs = data.get("information_needs", [])
        if not isinstance(raw_needs, list):
            raise ValueError("'information_needs' must be a list.")

        segment_count = len(document.parsed.segments)

        items = [
            self._parse_item(item, document, segment_count)
            for item in raw_items
        ]

        needs = [
            self._parse_need(need, document, segment_count)
            for need in raw_needs
        ]

        return DocumentAnalysis(
            document_id=document.document_id,
            document_name=document.name,
            summary=summary.strip(),
            items=items,
            information_needs=needs,
        )

    def _parse_item(
        self,
        raw: object,
        document: ReviewDocument,
        segment_count: int,
    ) -> ExtractedItem:
        if not isinstance(raw, dict):
            raise ValueError("Each extracted item must be an object.")

        kind = raw.get("kind")
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError("Each item must have a non-empty 'kind' string.")

        text = raw.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Each item must have a non-empty 'text' string.")

        index, segment_id, locator = self._resolve_segment(
            raw.get("segment_index"), document, segment_count
        )

        return ExtractedItem(
            kind=kind.strip(),
            text=text.strip(),
            segment_index=index,
            segment_id=segment_id,
            locator=locator,
        )

    def _parse_need(
        self,
        raw: object,
        document: ReviewDocument,
        segment_count: int,
    ) -> InformationNeed:
        if not isinstance(raw, dict):
            raise ValueError("Each information need must be an object.")

        question = raw.get("question")
        if not isinstance(question, str) or not question.strip():
            raise ValueError(
                "Each information need must have a non-empty 'question' string."
            )

        why = raw.get("why")
        if not isinstance(why, str) or not why.strip():
            raise ValueError(
                "Each information need must have a non-empty 'why' string."
            )

        if "research_query" not in raw:
            raise ValueError(
                "Each information need must contain 'research_query'."
            )

        research_query = raw.get("research_query")

        if research_query is not None:
            if not isinstance(research_query, str) or not research_query.strip():
                raise ValueError(
                    "'research_query' must be a non-empty string or null."
                )

            research_query = research_query.strip()

        index, segment_id, locator = self._resolve_segment(
            raw.get("segment_index"), document, segment_count
        )

        return InformationNeed(
            question=question.strip(),
            why=why.strip(),
            research_query=research_query,
            segment_index=index,
            segment_id=segment_id,
            locator=locator,
        )

    @staticmethod
    def _resolve_segment(
        raw_index: object,
        document: ReviewDocument,
        segment_count: int,
    ) -> tuple[int | None, str | None, str | None]:
        """Turn a claimed segment index into a real, addressable location."""
        if raw_index is None:
            return None, None, None

        # bool is an int in Python, and `true` in JSON must not silently become
        # segment 1.
        if not isinstance(raw_index, int) or isinstance(raw_index, bool):
            raise ValueError("'segment_index' must be an integer or null.")

        if segment_count == 0:
            # The document was presented as a single unanchored block, so there
            # is no location to resolve to and claiming one would be false.
            return None, None, None

        if not 0 <= raw_index < segment_count:
            raise ValueError(
                f"'segment_index' {raw_index} is outside this document's "
                f"{segment_count} segments."
            )

        segment = document.parsed.segments[raw_index]

        return (
            raw_index,
            document.segment_id(raw_index),
            segment.locator,
        )

    def parse_document_review(
            self,
            text: str,
            analysis: DocumentAnalysis,
            research_results: list[ResearchResult]
    ) -> DocumentReview:
        raw = self._base.parse_json(text)
        if not isinstance(raw, dict):
            raise ValueError("Document review response must be a JSON object.")

        findings_raw = raw.get("findings")
        if not isinstance(findings_raw, list):
            raise ValueError("'findings' must be a list.")

        valid_segment_ids = {
        item.segment_id
        for item in analysis.items
        if item.segment_id is not None
        }

        valid_segment_ids.update(
            need.segment_id
            for need in analysis.information_needs
            if need.segment_id is not None
        )

        flat_evidence = [
        evidence
        for result in research_results
        for evidence in result.evidence
        ]

        findings: list[ReviewFinding] = []

        for finding_raw in findings_raw:
            if not isinstance(finding_raw, dict):
                raise ValueError(
                    "Each finding must be an object."
                )
            category = finding_raw.get("category")
            if not isinstance(category, str) or not category.strip():
                raise ValueError(
                    "Each finding must have a non-empty 'category'."
                )
            category = category.strip()

            severity = finding_raw.get("severity")
            if severity not in ALLOWED_REVIEW_SEVERITIES:
                raise ValueError(
                    f"Invalid finding severity: {severity!r}"
                )

            status = finding_raw.get("status")
            if status not in ALLOWED_REVIEW_STATUSES:
                raise ValueError(
                    f"Invalid finding status: {status!r}"
                )

            summary = finding_raw.get("summary")

            if not isinstance(summary, str) or not summary.strip():
                raise ValueError(
                    "Each finding must have a non-empty 'summary'."
                )
            summary = summary.strip()

            recommendation = finding_raw.get("recommendation")
            if recommendation is not None:
                if (
                    not isinstance(recommendation, str)
                    or not recommendation.strip()
                ):
                    raise ValueError(
                        "'recommendation' must be a non-empty string or null."
                    )
                recommendation = recommendation.strip()

            segment_ids = finding_raw.get("segment_ids")
            if not isinstance(segment_ids, list) or not segment_ids:
                raise ValueError(
                    "Each finding must have at least one segment_id."
                )

            if not all(isinstance(segment_id, str)
            for segment_id in segment_ids
            ):
                raise ValueError(
                    "'segment_ids' must contain only strings."
                )

            invalid_segment_ids = [
                segment_id
                for segment_id in segment_ids
                if segment_id not in valid_segment_ids
            ]

            if invalid_segment_ids:
                raise ValueError(
                    "Finding referenced unknown segment IDs: "
                    f"{invalid_segment_ids}"
                )

            evidence_indices = finding_raw.get("evidence_indices")

            if not isinstance(evidence_indices, list):
                raise ValueError(
                    "'evidence_indices' must be a list."
                )
            if not all(isinstance(index, int) and not isinstance(index, bool)
            for index in evidence_indices
            ):
                raise ValueError(
                    "'evidence_indices' must contain only integers."
                )

            invalid_indices = [
            index
            for index in evidence_indices
            if index < 0 or index >= len(flat_evidence)
            ]
            if invalid_indices:
                raise ValueError(
                    "Finding referenced unknown evidence indices: "
                    f"{invalid_indices}"
                )
            finding_evidence = [
                flat_evidence[index]
                for index in evidence_indices
            ]

            findings.append(
                ReviewFinding(
                    category=category,
                    severity=severity,
                    status=status,
                    summary=summary,
                    recommendation=recommendation,
                    segment_ids=segment_ids,
                    evidence=finding_evidence,
                    # Derived from the document and the position in the
                    # response, so the same review produces the same ids and
                    # an action item can reference this finding rather than
                    # paraphrase it.
                    finding_id=f"{analysis.document_id}#{len(findings)}",
                )
            )

        return DocumentReview(
            document_id=analysis.document_id,
            document_name=analysis.document_name,
            findings=findings
        )

    def parse_cross_document_review(
        self,
        text: str,
        analyses: list[DocumentAnalysis],
        research_results: list[ResearchResult]
    ) -> CrossDocumentReview:
        raw = self._base.parse_json(text)

        if not isinstance(raw, dict):
            raise ValueError(
                "Cross-document review response must be a JSON object."
            )

        findings_raw = raw.get("findings")
        needs_raw = raw.get("new_information_needs")

        if not isinstance(findings_raw, list):
            raise ValueError(
                "'findings' must be a list."
            )

        if not isinstance(needs_raw, list):
            raise ValueError(
                "'new_information_needs' must be a list."
            )

        # Map every valid segment id to its trusted locator.
        #
        # Example:
        # {
        #     "doc_a:0": "line 1",
        #     "doc_b:3": "Budget!D4",
        # }
        valid_segments: dict[str, str | None] = {}

        flat_evidence = [
            evidence
            for result in research_results
            for evidence in result.evidence
        ]
        for analysis in analyses:
            for item in analysis.items:
                if item.segment_id is not None:
                    valid_segments[item.segment_id] = item.locator

            for need in analysis.information_needs:
                if need.segment_id is not None:
                    valid_segments[need.segment_id] = need.locator

        findings: list[ReviewFinding] = []

        for finding_raw in findings_raw:
            if not isinstance(finding_raw, dict):
                raise ValueError(
                    "Each cross-document finding must be an object."
                )

            category = finding_raw.get("category")

            if not isinstance(category, str) or not category.strip():
                raise ValueError(
                    "Each finding must have a non-empty 'category'."
                )

            category = category.strip()

            severity = finding_raw.get("severity")

            if severity not in ALLOWED_REVIEW_SEVERITIES:
                raise ValueError(
                    f"Invalid finding severity: {severity!r}"
                )

            status = finding_raw.get("status")

            if status not in ALLOWED_REVIEW_STATUSES:
                raise ValueError(
                    f"Invalid finding status: {status!r}"
                )

            summary = finding_raw.get("summary")

            if not isinstance(summary, str) or not summary.strip():
                raise ValueError(
                    "Each finding must have a non-empty 'summary'."
                )

            summary = summary.strip()

            recommendation = finding_raw.get("recommendation")

            if recommendation is not None:
                if (
                    not isinstance(recommendation, str)
                    or not recommendation.strip()
                ):
                    raise ValueError(
                        "'recommendation' must be a non-empty string or null."
                    )

                recommendation = recommendation.strip()

            segment_ids = finding_raw.get("segment_ids")

            if not isinstance(segment_ids, list) or not segment_ids:
                raise ValueError(
                    "Each finding must have at least one segment_id."
                )

            if not all(
                isinstance(segment_id, str)
                for segment_id in segment_ids
            ):
                raise ValueError(
                    "'segment_ids' must contain only strings."
                )

            invalid_segment_ids = [
                segment_id
                for segment_id in segment_ids
                if segment_id not in valid_segments
            ]

            if invalid_segment_ids:
                raise ValueError(
                    "Finding referenced unknown segment IDs: "
                    f"{invalid_segment_ids}"
                )
            
            evidence_indices = finding_raw.get("evidence_indices")

            if not isinstance(evidence_indices, list):
                raise ValueError(
                    "'evidence_indices' must be a list."
                )

            if not all(
                isinstance(index, int)
                and not isinstance(index, bool)
                for index in evidence_indices
            ):
                raise ValueError(
                    "'evidence_indices' must contain only integers."
                )

            invalid_indices = [
                index
                for index in evidence_indices
                if index < 0 or index >= len(flat_evidence)
            ]

            if invalid_indices:
                raise ValueError(
                    "Finding referenced unknown evidence indices: "
                    f"{invalid_indices}"
                )

            finding_evidence = [
                flat_evidence[index]
                for index in evidence_indices
            ]
            findings.append(
                ReviewFinding(
                    category=category,
                    severity=severity,
                    status=status,
                    summary=summary,
                    recommendation=recommendation,
                    segment_ids=segment_ids,
                    evidence=finding_evidence,
                    # No document to derive from: a cross-document finding
                    # belongs to the comparison, not to one file.
                    finding_id=f"cross#{len(findings)}",
                )
            )

        new_information_needs: list[InformationNeed] = []

        for need_raw in needs_raw:
            if not isinstance(need_raw, dict):
                raise ValueError(
                    "Each new information need must be an object."
                )

            question = need_raw.get("question")
            why = need_raw.get("why")
            research_query = need_raw.get("research_query")
            segment_id = need_raw.get("segment_id")

            if not isinstance(question, str) or not question.strip():
                raise ValueError(
                    "Each information need must have a non-empty 'question'."
                )

            question = question.strip()

            if not isinstance(why, str) or not why.strip():
                raise ValueError(
                    "Each information need must have a non-empty 'why'."
                )

            why = why.strip()

            if research_query is not None:
                if (
                    not isinstance(research_query, str)
                    or not research_query.strip()
                ):
                    raise ValueError(
                        "'research_query' must be a non-empty string or null."
                    )

                research_query = research_query.strip()

            if not isinstance(segment_id, str) or not segment_id.strip():
                raise ValueError(
                    "Each new information need must have a segment_id."
                )

            segment_id = segment_id.strip()

            if segment_id not in valid_segments:
                raise ValueError(
                    f"Unknown segment_id: {segment_id!r}"
                )

            # Do not trust Claude's locator copy.
            # The segment id is validated, so recover the real locator
            # from the backend data instead.
            locator = valid_segments[segment_id]

            new_information_needs.append(
                InformationNeed(
                    question=question,
                    why=why,
                    research_query=research_query,
                    segment_id=segment_id,
                    locator=locator,
                )
            )

        return CrossDocumentReview(
            findings=findings,
            new_information_needs=new_information_needs,
        ) 
    # ------------------------------------------------------------ final review

    def parse_final_review(
        self,
        text: str,
        findings: list[ReviewFinding],
    ) -> ReviewSynthesis:
        """Validate the synthesis: the summary, the verdict and the checklist.

        Stricter than it looks, in one specific way. Every action item names
        the findings it stands for, and an id that does not exist is dropped
        rather than shown. An item left with no surviving reference is dropped
        too, because an action nobody can trace back to a finding is exactly
        the fabrication this whole pipeline is built to prevent.

        A malformed response raises ValueError, and the caller falls back to a
        checklist derived mechanically from the findings. That is why this can
        afford to be strict: refusing costs a worse checklist, not the review.
        """
        raw = self._base.parse_json(text)

        executive_summary = raw.get("executive_summary")
        if not isinstance(executive_summary, str) or not executive_summary.strip():
            raise ValueError(
                "The final review must contain a non-empty 'executive_summary'."
            )

        readiness = raw.get("readiness")
        if readiness not in READINESS_LEVELS:
            raise ValueError(f"Invalid readiness: {readiness!r}")

        rationale = raw.get("readiness_rationale")
        if not isinstance(rationale, str) or not rationale.strip():
            raise ValueError(
                "The final review must explain its readiness verdict."
            )

        items_raw = raw.get("action_items")
        if not isinstance(items_raw, list):
            raise ValueError("'action_items' must be a list.")

        by_id = {
            finding.finding_id: finding
            for finding in findings
            if finding.finding_id
        }

        action_items: list[ActionItem] = []

        for item_raw in items_raw:
            if not isinstance(item_raw, dict):
                raise ValueError("Each action item must be an object.")

            title = item_raw.get("title")
            if not isinstance(title, str) or not title.strip():
                raise ValueError("Each action item must have a 'title'.")

            priority = item_raw.get("priority")
            if priority not in ACTION_PRIORITIES:
                raise ValueError(f"Invalid action priority: {priority!r}")

            why = item_raw.get("why_it_matters")
            if not isinstance(why, str) or not why.strip():
                raise ValueError(
                    "Each action item must explain why it matters."
                )

            what = item_raw.get("what_to_change")
            if not isinstance(what, str) or not what.strip():
                raise ValueError(
                    "Each action item must say what needs to change."
                )

            referenced = item_raw.get("finding_ids")
            if not isinstance(referenced, list):
                raise ValueError("'finding_ids' must be a list.")

            # Dropped, not rejected. One hallucinated id should cost that one
            # link, not the entire checklist.
            valid = [
                finding_id
                for finding_id in referenced
                if isinstance(finding_id, str) and finding_id in by_id
            ]

            if not valid:
                log.warning(
                    "dropping action item with no valid finding reference"
                )
                continue

            action_items.append(
                ActionItem(
                    action_id=f"action#{len(action_items)}",
                    title=title.strip(),
                    priority=priority,
                    why_it_matters=why.strip(),
                    what_to_change=what.strip(),
                    finding_ids=valid,
                    # Derived here rather than taken from the response. The
                    # documents an action touches are a fact about the findings
                    # it references, so there is nothing for a model to get
                    # wrong.
                    document_ids=sorted(
                        {
                            by_id[finding_id].finding_id.split("#")[0]
                            for finding_id in valid
                        }
                    ),
                )
            )

        if not action_items:
            raise ValueError(
                "The final review produced no usable action items."
            )

        narrative = raw.get("narrative")

        return ReviewSynthesis(
            executive_summary=executive_summary.strip(),
            readiness=readiness,
            readiness_rationale=rationale.strip(),
            action_items=action_items,
            narrative=narrative.strip() if isinstance(narrative, str) else "",
            source="model",
        )
