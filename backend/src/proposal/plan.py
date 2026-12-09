"""The last cheap moment to notice the proposal is wrong.

Before anything is written, the consultant sees what is about to be written
from: the client, the objective, the scope, the timeline, the pricing model,
what is still missing, what Vault drafted, and what has not been read. Fixing a
wrong scope here costs a sentence. Fixing it after thirteen sections have been
generated costs the generation.

This module builds no prose and calls no model. It reads the ledger, groups it,
and reports three things a person acts on:

    the shape        what the proposal will say, per slot
    the gaps         what is missing, blocking or merely recommended
    the provenance   what came from where, and what nobody has read yet

That last one is the point. A plan screen that shows the values without saying
where they came from reads as agreed, and half of them may be a model's
proposal that nobody has looked at.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from proposal.checks import Risk
from proposal.ledger import (
    blocking_slots,
    can_export,
    draftable_slots,
    for_slot,
    is_plan_ready,
    recommended_gaps,
    slot_status,
    unconfirmed_assumptions,
)
from proposal.model import Fact, ProposalState


@dataclass(frozen=True)
class PlanEntry:
    """One slot as the plan shows it."""

    slot_id: str
    label: str
    status: str
    commitment: bool
    facts: list[Fact] = field(default_factory=list)
    # True when every value here came from a model and nobody has confirmed
    # it. Rendered differently, because "Timeline: 12 weeks" and "Timeline:
    # 12 weeks, which we suggested and you have not read" are different
    # sentences.
    all_unread: bool = False


@dataclass(frozen=True)
class ProposalPlan:
    """Everything the plan screen renders."""

    entries: list[PlanEntry] = field(default_factory=list)
    risks: list[Risk] = field(default_factory=list)
    blocking: list[str] = field(default_factory=list)
    recommended: list[str] = field(default_factory=list)
    draftable: list[str] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    ready: bool = False
    exportable: bool = False


def build(state: ProposalState, risks: list[Risk] | None = None) -> ProposalPlan:
    """Assemble the plan. Reads state, decides nothing."""
    unread = {fact.fact_id for fact in unconfirmed_assumptions(state)}

    entries: list[PlanEntry] = []

    for slot in state.slots:
        facts = for_slot(state.facts, slot.slot_id)
        status = slot_status(slot, state.facts)

        # A slot with nothing in it and no decision against it is already
        # reported under `blocking` or `recommended`. Repeating it here as an
        # empty row makes the plan longer without making it clearer.
        if not facts and status == "empty":
            continue

        entries.append(
            PlanEntry(
                slot_id=slot.slot_id,
                label=slot.label,
                status=status,
                commitment=slot.commitment,
                facts=facts,
                all_unread=bool(facts)
                and all(fact.fact_id in unread for fact in facts),
            )
        )

    return ProposalPlan(
        entries=entries,
        risks=_ordered(risks or []),
        blocking=[slot.slot_id for slot in blocking_slots(state)],
        recommended=[slot.slot_id for slot in recommended_gaps(state)],
        draftable=[slot.slot_id for slot in draftable_slots(state)],
        unread=sorted(unread),
        ready=is_plan_ready(state),
        exportable=can_export(state),
    )


# Worst first, and within a severity the traceable ones first, because a risk
# that names two facts is one the reader can go and look at.
_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}


def _ordered(risks: list[Risk]) -> list[Risk]:
    return sorted(
        risks,
        key=lambda risk: (
            _SEVERITY_RANK.get(risk.severity, 9),
            0 if risk.fact_ids else 1,
        ),
    )
