"""A checklist derived from the findings, with no model involved.

The fallback for the final stage. It runs when the model's synthesis cannot be
validated, and it is deliberately not a stub: the action checklist is the main
thing a person uses this feature for, and degrading to an empty panel with an
apology would make a failed parse feel like a failed review.

What it can do honestly, it does. Findings already carry a category, a
severity, a document and a recommendation, all produced by stages that read the
documents. Grouping by category and reporting what is in each group states only
facts that are already in hand.

What it cannot do, it does not attempt. It will not write "Complete the pricing
structure" from a set of findings about cost, because that phrasing is a
judgement about what the documents need and this module has no basis for one.
It says "Resolve the cost issues" and lets the findings underneath speak. The
result carries `source="derived"` so the interface can say where it came from,
because a reader deciding whether to trust a verdict deserves to know whether a
model wrote it or a `groupby` did.
"""

from __future__ import annotations

from review.model import (
    ActionItem,
    ReviewFinding,
    ReviewSynthesis,
    clamp_readiness,
)

# Ordered worst first, matching the frontend's SEVERITY_ORDER. A group takes
# the severity of its worst member, because a task containing one critical
# finding is a critical task.
SEVERITY_RANK = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
    "info": 4,
}

# An action item is by definition something to do, so an "info" finding becomes
# a low-priority task rather than an info-priority one, which would not be a
# priority at all.
PRIORITY_FOR_SEVERITY = {
    "critical": "critical",
    "high": "high",
    "medium": "medium",
    "low": "low",
    "info": "low",
}


def derive_synthesis(
    findings: list[ReviewFinding],
    *,
    document_names: dict[str, str] | None = None,
    narrative: str = "",
) -> ReviewSynthesis:
    """Group findings into tasks mechanically. Never raises."""
    if not findings:
        return ReviewSynthesis(
            executive_summary=(
                "No findings were raised, so there is nothing to act on."
            ),
            readiness="ready",
            readiness_rationale=(
                "Every document that could be read produced no findings."
            ),
            action_items=[],
            narrative=narrative,
            source="derived",
        )

    grouped: dict[str, list[ReviewFinding]] = {}
    for finding in findings:
        grouped.setdefault(finding.category, []).append(finding)

    # Worst group first, then largest, so the top of the checklist is where the
    # work is.
    ordered = sorted(
        grouped.items(),
        key=lambda entry: (
            min(SEVERITY_RANK.get(f.severity, 9) for f in entry[1]),
            -len(entry[1]),
        ),
    )

    action_items: list[ActionItem] = []

    for category, group in ordered:
        worst = min(group, key=lambda f: SEVERITY_RANK.get(f.severity, 9))
        label = category.replace("_", " ").strip() or "review"

        action_items.append(
            ActionItem(
                action_id=f"action#{len(action_items)}",
                title=f"Resolve the {label} findings",
                priority=PRIORITY_FOR_SEVERITY.get(worst.severity, "low"),
                why_it_matters=_why(group, label),
                what_to_change=_what(group),
                finding_ids=[f.finding_id for f in group if f.finding_id],
                document_ids=sorted(
                    {
                        f.finding_id.split("#")[0]
                        for f in group
                        if f.finding_id
                    }
                ),
            )
        )

    readiness = clamp_readiness("ready", findings)

    return ReviewSynthesis(
        executive_summary=_summary(findings, document_names),
        readiness=readiness,
        readiness_rationale=_rationale(findings),
        action_items=action_items,
        narrative=narrative,
        source="derived",
    )


def _why(group: list[ReviewFinding], label: str) -> str:
    counts = _counts(group)
    parts = ", ".join(
        f"{count} {severity}" for severity, count in counts.items()
    )
    plural = "finding" if len(group) == 1 else "findings"
    return (
        f"{len(group)} {label} {plural} were raised ({parts}). "
        "Each one is listed below with its location in the document."
    )


def _what(group: list[ReviewFinding]) -> str:
    """The recommendations the findings already carry, deduplicated.

    Nothing new is written here. A finding without a recommendation
    contributes nothing rather than having one invented for it.
    """
    seen: list[str] = []
    for finding in group:
        text = (finding.recommendation or "").strip()
        if text and text not in seen:
            seen.append(text)

    if not seen:
        return (
            "The findings below describe the problem but did not carry a "
            "suggested correction. Read them and decide the change."
        )

    if len(seen) == 1:
        return seen[0]

    return " ".join(f"{index}. {text}" for index, text in enumerate(seen, 1))


def _summary(
    findings: list[ReviewFinding],
    document_names: dict[str, str] | None,
) -> str:
    counts = _counts(findings)
    parts = ", ".join(
        f"{count} {severity}" for severity, count in counts.items()
    )
    documents = len(document_names or {}) or len(
        {f.finding_id.split("#")[0] for f in findings if f.finding_id}
    )
    plural = "document" if documents == 1 else "documents"

    return (
        f"{len(findings)} findings were raised across {documents} {plural} "
        f"({parts}). They are grouped below by the kind of problem they "
        "describe. This summary was assembled from the findings themselves "
        "rather than written, so read the groups rather than this line."
    )


def _rationale(findings: list[ReviewFinding]) -> str:
    counts = _counts(findings)

    if counts.get("critical"):
        return (
            f"{counts['critical']} critical findings are open. A document "
            "with an unresolved critical finding should not be sent."
        )
    if counts.get("high"):
        return (
            f"{counts['high']} high-severity findings are open. They are "
            "corrections rather than blockers, but they are visible to the "
            "reader."
        )
    return (
        "Nothing critical or high-severity was raised. The remaining findings "
        "are worth reading before sending."
    )


def _counts(findings: list[ReviewFinding]) -> dict[str, int]:
    """Severity counts, worst first."""
    counts: dict[str, int] = {}
    for finding in findings:
        counts[finding.severity] = counts.get(finding.severity, 0) + 1

    return dict(
        sorted(counts.items(), key=lambda item: SEVERITY_RANK.get(item[0], 9))
    )
