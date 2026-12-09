from __future__ import annotations

from dataclasses import dataclass, field
from LLM.model import Evidence
from documents.model import ParsedDocument


@dataclass(frozen=True)
class DocumentProvenance:
    """Where a document came from.

    A file inside a ZIP has to stay distinguishable from the same file uploaded
    on its own, both for the reader and for the id derived from it.
    """

    origin: str
    archive_name: str | None = None
    internal_path: str | None = None

    @property
    def source_path(self) -> str:
        """The address this document is known by within the request."""
        if self.internal_path and self.archive_name:
            return f"{self.archive_name}!{self.internal_path}"
        return self.internal_path or self.archive_name or ""


@dataclass(frozen=True)
class ReviewDocument:
    """One parsed document, carrying a stable identity for the whole review.

    `document_id` is derived from the content and the source path rather than
    from arrival order, so re-running a review over the same files reproduces
    the same ids, and two copies of one file that arrived by different routes
    stay separate documents.
    """

    document_id: str
    provenance: DocumentProvenance
    parsed: ParsedDocument

    @property
    def name(self) -> str:
        return self.parsed.name

    @property
    def file_type(self) -> str:
        return self.parsed.file_type

    def segment_id(self, index: int) -> str:
        """Address one segment uniquely across every document in the review."""
        return f"{self.document_id}:{index}"


@dataclass(frozen=True)
class ExtractedItem:
    """One piece of information found in a document.

    `kind` is an open label, not an enumeration. Constraining it would make the
    reviewer see only the categories someone thought of in advance, and the
    instruction is that documents have no fixed roles.
    """

    kind: str
    text: str
    segment_index: int | None = None
    segment_id: str | None = None
    locator: str | None = None


@dataclass(frozen=True)
class InformationNeed:
    """Something the document asserts that the document cannot settle.

    Recorded, not answered. A claim that a feature exists or that a tier
    supports something is exactly what must not be judged from the model's own
    memory, so it leaves this stage as an open question with a place to look.
    """

    question: str
    why: str
    research_query: str | None = None
    segment_index: int | None = None
    segment_id: str | None = None
    locator: str | None = None


@dataclass(frozen=True)
class DocumentAnalysis:
    """What one document contains, on its own terms."""

    document_id: str
    document_name: str
    summary: str
    items: list[ExtractedItem] = field(default_factory=list)
    information_needs: list[InformationNeed] = field(default_factory=list)


@dataclass(frozen=True)
class DocumentFailure:
    """A file that could not be read or could not be analysed.

    Carried through to the result rather than raised. One unreadable file in a
    set of ten is a fact about that file, not a reason to abandon the review.
    """

    name: str
    stage: str
    error: str
    document_id: str | None = None
    provenance: DocumentProvenance | None = None


@dataclass(frozen=True)
class ReviewFinding:
    """One thing the reviewer found wrong, and where.

    `finding_id` is assigned by the parser from the document and the position
    in the response, so it is stable for a given review and can be referenced
    by an action item. Without it the synthesis stage would have to quote
    findings back by their text, which is how a reference turns into a
    paraphrase and then into something the document never said.
    """

    category: str
    severity: str
    status: str
    summary: str
    recommendation: str | None = None
    segment_ids: list[str] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    finding_id: str = ""

@dataclass(frozen=True)
class DocumentReview:
    document_id: str
    document_name: str
    findings: list[ReviewFinding] = field(default_factory=list)

@dataclass(frozen=True)
class CrossDocumentReview:
    findings: list[ReviewFinding] = field(default_factory=list)
    new_information_needs: list[InformationNeed] = field(default_factory=list)


# How ready the set of documents is to leave the building. Ordered worst to
# best, because the only automatic move allowed on this value is downwards:
# see `clamp_readiness`.
READINESS_LEVELS = (
    "blocked",
    "not_ready",
    "needs_edits",
    "ready",
)

# What a task is worth doing before. Deliberately the finding severities minus
# "info", because an action item is by definition something to do.
ACTION_PRIORITIES = ("critical", "high", "medium", "low")


@dataclass(frozen=True)
class ActionItem:
    """One concrete task, standing for the findings that demand it.

    The unit the reviewer's output is meant to be used in. A consultant does
    not work through fifty findings; they complete the pricing table, confirm
    the subscription tier, and reconcile the two scopes. Several findings
    usually turn out to be the same task said in different places, and that
    grouping is the whole point of this type.

    `finding_ids` is validated against the findings that actually exist, so an
    item can never point at something the review did not produce. An item left
    with no valid references is dropped rather than shown.
    """

    action_id: str
    title: str
    priority: str
    why_it_matters: str
    what_to_change: str
    finding_ids: list[str] = field(default_factory=list)
    document_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ReviewSynthesis:
    """The top of the review: what it amounts to and what to do about it.

    Produced by the final stage from findings that earlier stages already
    grounded. It reorganises; it never adds. `source` records whether a model
    wrote it or whether it was derived mechanically from the findings after the
    model's output could not be validated, because those deserve different
    trust and the reader should be able to tell.
    """

    executive_summary: str
    readiness: str
    readiness_rationale: str
    action_items: list[ActionItem] = field(default_factory=list)
    narrative: str = ""
    source: str = "model"


def clamp_readiness(level: str, findings: list[ReviewFinding]) -> str:
    """Never let a verdict read better than the findings underneath it.

    A model that has just been handed four critical findings and answers
    "ready" is the single most damaging thing this feature could output, and it
    is not a hypothetical: summarisation drifts optimistic. The severity counts
    are facts produced by earlier stages, so they win.

    Only downgrades. A cautious verdict over mild findings is the reviewer
    being careful, which is allowed.
    """
    severities = {finding.severity for finding in findings}

    if "critical" in severities:
        ceiling = "not_ready"
    elif "high" in severities:
        ceiling = "needs_edits"
    else:
        return level if level in READINESS_LEVELS else "ready"

    if level not in READINESS_LEVELS:
        return ceiling

    return min(level, ceiling, key=READINESS_LEVELS.index)