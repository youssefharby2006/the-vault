"""What is wrong with this proposal before anyone writes it.

Two detectors, and they are deliberately different in kind.

`missing_risks` runs no model at all. The things that get left out of a
proposal and cost money later are the same things every time: no support
period, no acceptance criteria, no change control, no data ownership, no
exclusions. That is a checklist, and a checklist is better than a model here
because it cannot have an off day and cannot be talked out of an item.

`contradictions` runs one Claude call over the ledger and must cite the two
facts it is comparing. A contradiction that cannot name both sides is dropped,
which is the same rule the reviewer applies to findings and the wizard applies
to follow-up questions: a claim about the material has to point at the
material.

What is deliberately not here is a general feasibility sweep. Feasibility is
checked where a claim is made, in the drafting stage, against real evidence.
Running it again over the whole ledger would cost a retrieval and a Claude call
per commitment, on a machine where that is minutes, to re-ask questions that
were either already asked or were never grounded in the first place.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from claude.interface import ClaudeClient
from claude.model import ClaudeRequest
from config import CLAUDE_TIMEOUT_SECONDS
from proposal.ledger import for_slot, slot_status
from proposal.model import ProposalState
from proposal.parser import RiskParser
from proposal.prompts import build_contradiction_prompt
from timing import elapsed_ms, log_timing

log = logging.getLogger(__name__)

PARSE_ATTEMPTS = 2

RiskSeverity = str


@dataclass(frozen=True)
class Risk:
    """One thing worth fixing before this is written.

    `fact_ids` is what makes it traceable. A risk about the ledger names the
    part of the ledger it is about; a risk about something absent names
    nothing, and says so by being empty.
    """

    kind: str
    severity: RiskSeverity
    summary: str
    suggestion: str
    slot_ids: list[str] = field(default_factory=list)
    fact_ids: list[str] = field(default_factory=list)


# The clauses whose absence costs money. Each is a slot that should carry
# something, plus what the omission actually does. Written as consequences
# rather than as rules, because "no change control" means nothing to someone
# who has not been burned by it yet.
OMISSIONS: tuple[tuple[str, str, str, str], ...] = (
    (
        "exclusions",
        "high",
        "Nothing is written down as out of scope.",
        "List what is not included. On a fixed fee this is the sentence that "
        "decides who pays when the client asks for one more thing.",
    ),
    (
        "assumptions",
        "high",
        "No assumptions are recorded.",
        "State what has to be true for the timeline to hold: client "
        "availability, data quality, access, existing licences.",
    ),
    (
        "success_criteria",
        "medium",
        "There is no agreed definition of done.",
        "Say what the client will measure. Without it, sign-off is a matter "
        "of opinion at the point where opinion is expensive.",
    ),
)

# Things a proposal should say that no slot asks for directly. Detected by
# looking for the words in the ledger, which is crude and honest: it finds the
# proposal that forgot, and it does not pretend to judge the one that did not.
MISSING_TOPICS: tuple[tuple[str, tuple[str, ...], str, str, str], ...] = (
    (
        "support_period",
        ("support", "hypercare", "warranty", "aftercare"),
        "medium",
        "No post-launch support period is defined.",
        "Say how long after go-live the firm is on the hook, and for what. "
        "Silence here usually means indefinite.",
    ),
    (
        "change_control",
        ("change request", "change control", "variation", "scope change"),
        "medium",
        "There is no change control mechanism.",
        "Say how a change to scope gets priced and agreed. Without it, every "
        "change is a negotiation from zero.",
    ),
    (
        "data_ownership",
        ("data ownership", "owns the data", "data protection", "gdpr"),
        "low",
        "Data ownership and handling are not addressed.",
        "State who owns the migrated data and what happens to it at the end "
        "of the engagement.",
    ),
)


def missing_risks(state: ProposalState) -> list[Risk]:
    """The checklist. No model, no network, no judgement calls."""
    risks: list[Risk] = []

    by_id = {slot.slot_id: slot for slot in state.slots}

    for slot_id, severity, summary, suggestion in OMISSIONS:
        slot = by_id.get(slot_id)
        if slot is None:
            continue

        status = slot_status(slot, state.facts)

        # Dismissed means the consultant considered it and said no. Reporting
        # it again is not diligence, it is nagging.
        if status in ("answered", "dismissed"):
            continue

        risks.append(
            Risk(
                kind="omission",
                severity=severity,
                summary=summary,
                suggestion=suggestion,
                slot_ids=[slot_id],
            )
        )

    haystack = " ".join(fact.value.lower() for fact in state.facts)

    for kind, words, severity, summary, suggestion in MISSING_TOPICS:
        if any(word in haystack for word in words):
            continue

        risks.append(
            Risk(
                kind=kind,
                severity=severity,
                summary=summary,
                suggestion=suggestion,
            )
        )

    return risks


class ContradictionCheck:
    """One Claude call over the ledger, with every finding traced to two facts."""

    def __init__(self, client: ClaudeClient, parser: RiskParser | None = None):
        self._client = client
        self._parser = parser or RiskParser()

    async def run(self, state: ProposalState) -> list[Risk]:
        """Contradictions between facts the consultant has given.

        Runs on the sanitized ledger, like everything else that leaves. The
        caller restores.
        """
        if len(state.facts) < 2:
            return []

        started = time.perf_counter()

        request = ClaudeRequest(
            build_contradiction_prompt(state),
            "proposal_contradictions",
            CLAUDE_TIMEOUT_SECONDS,
        )

        for attempt in range(PARSE_ATTEMPTS):
            response = await self._client.run(request)

            if not response.success:
                raise RuntimeError(
                    response.error or "Claude contradiction check failed."
                )

            try:
                risks = self._parser.parse_contradictions(
                    response.text, state.facts
                )
                break
            except ValueError:
                if attempt == PARSE_ATTEMPTS - 1:
                    raise
        else:  # pragma: no cover - the loop always breaks or raises
            raise RuntimeError("Contradiction retry loop exited unexpectedly.")

        log_timing(
            "stage",
            stage="contradictions",
            total_ms=elapsed_ms(started),
            facts=len(state.facts),
            found=len(risks),
            status="ok",
        )

        return risks


def unconfirmed_risk(state: ProposalState) -> Risk | None:
    """The export gate, said as a risk so it appears with the others.

    Not a detector so much as a translation: the plan screen should not make
    the reader hunt for the reason the export button is off.
    """
    from proposal.ledger import unconfirmed_assumptions

    pending = unconfirmed_assumptions(state)

    if not pending:
        return None

    return Risk(
        kind="unconfirmed",
        severity="high",
        summary=(
            f"{len(pending)} value"
            f"{'' if len(pending) == 1 else 's'} were drafted by Vault and "
            "have not been read."
        ),
        suggestion=(
            "Read each one and confirm or replace it. Nothing Vault wrote "
            "leaves in the document until you have."
        ),
        slot_ids=sorted({fact.slot_id for fact in pending}),
        fact_ids=[fact.fact_id for fact in pending],
    )


def slots_with_facts(state: ProposalState) -> list[tuple[str, list[str]]]:
    """Every answered slot and what it says. Used by the plan and the prompt."""
    return [
        (slot.slot_id, [fact.value for fact in for_slot(state.facts, slot.slot_id)])
        for slot in state.slots
        if for_slot(state.facts, slot.slot_id)
    ]
