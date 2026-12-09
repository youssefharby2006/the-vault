import json
import logging
from collections.abc import Mapping
from typing import Any

from orchestration.commands import LOCAL_SOURCES


def merge_state_update(
    current: dict[str, Any],
    update: Mapping[str, Any],
) -> None:
    """Apply a node update using the reducers defined by VaultState."""
    for key, value in update.items():
        if key == "evidence" and isinstance(value, list):
            current[key] = [*current.get(key, []), *value]
        else:
            current[key] = value


def log_vault_state(
    logger: logging.Logger,
    *,
    operation: str,
    state: Mapping[str, Any],
    trace_id: str | None = None,
    duration_ms: int | None = None,
) -> None:
    """Log useful state metadata without dumping retrieved document text.

    `trace_id` keeps concurrent requests separable in a shared log file, and
    `duration_ms` is the wall time of the node that produced this update.
    """
    fields = [f"operation={operation}"]
    if trace_id is not None:
        fields.insert(0, f"trace={trace_id}")
    if duration_ms is not None:
        fields.append(f"duration_ms={duration_ms}")

    logger.info(
        "VaultState %s state=%s",
        " ".join(fields),
        json.dumps(_summarize_state(state), ensure_ascii=False, default=str),
    )


def log_query_summary(
    logger: logging.Logger,
    *,
    trace_id: str,
    state: Mapping[str, Any],
    stage_latency_ms: Mapping[str, int],
    total_ms: int,
    error: str | None = None,
) -> None:
    """Emit the one-line-per-query record required by FR-29.

    Routing decision, retrieval confidence, answer origin, citation count and
    per-stage latency, all on a single greppable line.
    """
    record = {
        "trace_id": trace_id,
        "routing_decision": _routing_decision(state),
        "confidence": _confidence(state),
        "answer_origin": _answer_origin(state),
        "citation_count": len(state.get("sources", [])),
        "planned_query_count": len(state.get("planned_queries", [])),
        "latency_ms": {**dict(stage_latency_ms), "total": total_ms},
        "error": error,
    }
    logger.info(
        "VaultQuery %s",
        json.dumps(record, ensure_ascii=False, default=str),
    )


def _routing_decision(state: Mapping[str, Any]) -> str:
    """Which branch `route_evaluation` took, reconstructed from the state."""
    if state.get("source") == "attachments":
        return "attachments"
    if "evaluations" not in state:
        return "unknown"
    if state.get("missing_information"):
        return "needs_external"
    return "sufficient"


def _confidence(state: Mapping[str, Any]) -> float | None:
    """Fraction of planned queries the evaluator judged sufficient.

    This is a coarse stand-in, not the calibrated retrieval-confidence signal
    FR-9 asks for. It is logged so the real signal has a baseline to beat.
    """
    evaluations = state.get("evaluations") or []
    if not evaluations:
        return None
    sufficient = sum(1 for item in evaluations if not item.missing_information)
    return round(sufficient / len(evaluations), 4)


def _answer_origin(state: Mapping[str, Any]) -> str:
    """internal, external, mixed, or none, judged by the evidence actually used."""
    origins = {item.source for item in state.get("evidence", [])}
    if not origins:
        return "none"
    if origins == {"internal"}:
        return "internal"
    if "internal" not in origins:
        return "external"
    return "mixed"


def _summarize_state(state: Mapping[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    # A ClickUp command's question, and the titles and links it is answered
    # from, name the client (FR-30). Sizes and counts for those, like every
    # other body of text here.
    local = state.get("source") in LOCAL_SOURCES

    if "question" in state:
        if local:
            summary["question_chars"] = len(state.get("question") or "")
        else:
            summary["question"] = state["question"]

    if "planned_queries" in state:
        # On the command path these are the person's questions, word for word.
        if local:
            summary["planned_query_count"] = len(state.get("planned_queries") or [])
        else:
            summary["planned_queries"] = list(state.get("planned_queries", []))

    # Name, type and size only. The document is the user's own upload and its
    # text never goes to the log file (FR-30), but a query answered against an
    # attachment has to be distinguishable from one that was not.
    if "document" in state:
        document = state["document"]
        summary["document"] = {
            "name": document.name,
            "file_type": document.file_type,
            "content_chars": len(document.content),
        }

    if "document_requests" in state:
        summary["document_requests"] = list(state.get("document_requests", []))

    # Sizes, not quotes. The upload is the most sensitive text in the trace,
    # so it gets the same treatment as every other body of text here: counted,
    # never written out. Named for what it holds so the list of bare integers
    # does not read as a mystery.
    if "document_evidence" in state:
        summary["document_evidence_chars"] = [
            len(item) for item in state.get("document_evidence", [])
        ]

    if "internal_results" in state:
        summary["internal_results"] = [
            [
                {
                    "id": chunk.id,
                    "source": chunk.source,
                    "score": round(chunk.score, 6),
                    "text_chars": len(chunk.text),
                }
                for chunk in chunks
            ]
            for chunks in state.get("internal_results", [])
        ]

    if "evaluations" in state:
        summary["evaluations"] = [
            {
                "query": evaluation.query,
                "sufficient": not evaluation.missing_information,
                "usable_chunk_indices": evaluation.usable_chunk_indices,
                "missing_information": evaluation.missing_information,
            }
            for evaluation in state.get("evaluations", [])
        ]

    if "missing_information" in state:
        summary["missing_information"] = list(
            state.get("missing_information", [])
        )

    if "external_results" in state:
        summary["external_results"] = [
            {
                "query": response.query,
                "results": [
                    {
                        "id": item.id,
                        "title": item.title,
                        "url": item.url,
                        "text_chars": len(item.text),
                    }
                    for item in response.results
                ],
            }
            for response in state.get("external_results", [])
        ]

    if "external_reviews" in state:
        summary["external_reviews"] = [
            {
                "title": review.title,
                "url": review.url,
                "text_chars": len(review.relevant_evidence),
            }
            for review in state.get("external_reviews", [])
        ]

    if "evidence" in state:
        summary["evidence"] = [
            {
                "citation": index,
                "source": item.source,
                "text_chars": len(item.text),
            }
            if local
            else {
                "citation": index,
                "source": item.source,
                "title": item.title,
                "url": item.url,
                "text_chars": len(item.text),
            }
            for index, item in enumerate(state.get("evidence", []), start=1)
        ]

    # Ids and counts only. A reference's title is routinely the client's name
    # and the registry is the map back to every name in the request (FR-30).
    if "attachments" in state:
        summary["attachments"] = [
            {"reference_id": item.get("reference_id"), "provider": item.get("provider")}
            for item in state.get("attachments", [])
            if isinstance(item, dict)
        ]

    if "attachment_failures" in state:
        summary["attachment_failures"] = [
            {"reference_id": item.get("reference_id"), "reason": item.get("reason")}
            for item in state.get("attachment_failures", [])
            if isinstance(item, dict)
        ]

    if "attachments_read" in state:
        summary["attachments_read"] = state.get("attachments_read")

    if "sources" in state:
        if local:
            summary["source_count"] = len(state.get("sources") or [])
        else:
            summary["sources"] = list(state.get("sources", []))

    if "final_answer" in state:
        summary["final_answer_chars"] = len(state.get("final_answer", ""))

    return summary
