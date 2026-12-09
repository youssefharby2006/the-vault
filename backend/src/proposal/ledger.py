"""Operations on the fact ledger.

Pure functions over lists, not methods on a stateful object, because the server
holds no proposal between turns. Everything here takes the state it is given
and returns a new one, which is what makes the whole builder safe to run on a
stateless API.

Two questions this module exists to answer, and they are the ones the rest of
the feature is built around:

    is the plan ready       every required core slot answered or deferred
    can this be exported    nothing the model invented is unconfirmed

Both are computed from the facts rather than tracked alongside them, so there
is no second copy of the truth to drift.
"""

from __future__ import annotations

from proposal.model import (
    Fact,
    FactOrigin,
    ProposalState,
    Slot,
    SlotStatus,
    fact_id_for,
)
from proposal.slots import is_commitment


def make_fact(
    slot_id: str,
    value: str,
    origin: FactOrigin,
    *,
    evidence: str | None = None,
    confirmed: bool = False,
) -> Fact:
    """Build a fact with its id and its commitment flag both derived.

    Neither is a parameter on purpose. The id comes from the content so the
    same value never lands twice, and the commitment flag comes from the slot
    catalogue so nothing upstream can decide that a price is not binding.
    """
    cleaned = " ".join(value.split())

    return Fact(
        fact_id=fact_id_for(slot_id, cleaned),
        slot_id=slot_id,
        value=cleaned,
        origin=origin,
        evidence=evidence,
        confirmed=confirmed,
        commitment=is_commitment(slot_id),
    )


def upsert(facts: list[Fact], incoming: Fact) -> list[Fact]:
    """Add a fact, or replace the one that already says the same thing.

    Keyed on `fact_id`, which is derived from the slot and the value, so
    re-running extraction over the same brief updates provenance rather than
    duplicating the ledger. A slot holds as many facts as it needs: a scope is
    several statements, not one.
    """
    replaced = False
    result: list[Fact] = []

    for existing in facts:
        if existing.fact_id == incoming.fact_id:
            result.append(incoming)
            replaced = True
        else:
            result.append(existing)

    if not replaced:
        result.append(incoming)

    return result


def upsert_all(facts: list[Fact], incoming: list[Fact]) -> list[Fact]:
    result = list(facts)
    for fact in incoming:
        result = upsert(result, fact)
    return result


def confirm(facts: list[Fact], fact_id: str) -> list[Fact]:
    """Mark one fact as checked by a person. The only way to pass the gate."""
    from dataclasses import replace

    return [
        replace(fact, confirmed=True) if fact.fact_id == fact_id else fact
        for fact in facts
    ]


def for_slot(facts: list[Fact], slot_id: str) -> list[Fact]:
    return [fact for fact in facts if fact.slot_id == slot_id]


def slot_status(slot: Slot, facts: list[Fact]) -> SlotStatus:
    """Answered is derived from the ledger. Only decisions are stored.

    Keeping an `answered` flag next to the facts would create a second copy of
    the truth, and the failure mode is a checklist that ticks a slot nothing
    actually answers.
    """
    if slot.override is not None:
        return slot.override

    return "answered" if for_slot(facts, slot.slot_id) else "empty"


def blocking_slots(state: ProposalState) -> list[Slot]:
    """Required core slots that are neither answered nor deferred.

    The list the plan screen shows as "still needed". Derived slots never
    appear here, which is the property that bounds the wizard.
    """
    return [
        slot
        for slot in state.slots
        if slot.kind == "core"
        and slot.required
        and slot_status(slot, state.facts) == "empty"
    ]


def is_plan_ready(state: ProposalState) -> bool:
    """Whether discovery has enough to show a plan."""
    return not blocking_slots(state)


def recommended_gaps(state: ProposalState) -> list[Slot]:
    """Non-blocking core slots that are still empty.

    Warned about at the completeness check rather than enforced. A proposal
    with no exclusions list is a real commercial risk and a bad reason to
    refuse to continue.
    """
    return [
        slot
        for slot in state.slots
        if slot.kind == "core"
        and not slot.required
        and slot_status(slot, state.facts) == "empty"
    ]


def draftable_slots(state: ProposalState) -> list[Slot]:
    """Slots Vault may propose an answer for, right now.

    Three conditions, all of which must hold:

      the catalogue allows it   a capability, not a client's to grant
      the wizard has asked      Vault answers a question that went unanswered,
                                never one nobody was given a chance at
      nothing answers it yet    including a deferred slot, which is exactly
                                the "I was asked and I do not have one" case

    That middle condition is the one that matters. Drafting a scope nobody was
    ever asked about is not assistance, it is the wizard writing the proposal
    and telling the consultant afterwards.

    It is a design rule rather than a security boundary. `asked` crosses the
    wire and a determined client could claim it. The boundary is the export
    gate: a drafted value is `model_assumed`, and nothing `model_assumed`
    leaves without a person reading it.
    """
    return [
        slot
        for slot in state.slots
        if slot.draftable
        and slot.asked
        and slot_status(slot, state.facts) in ("empty", "deferred")
    ]


def unconfirmed_assumptions(state: ProposalState) -> list[Fact]:
    """What stands between this proposal and an export.

    Values nobody said out loud. The model filled them in and no person has
    looked at them. Everything else has an author: a consultant, a brief with
    a locator, or the Vault with a citation.

    Named for the origin rather than for the commitment flag, because that is
    what it now tests. See Fact.needs_confirmation.
    """
    return [fact for fact in state.facts if fact.needs_confirmation]


def can_export(state: ProposalState) -> bool:
    return not unconfirmed_assumptions(state)


def derived_slots(state: ProposalState, parent: str | None = None) -> list[Slot]:
    """The follow-up questions discovery has added, optionally under one core
    slot. Used to enforce the budgets in slots.py."""
    return [
        slot
        for slot in state.slots
        if slot.kind == "derived"
        and (parent is None or slot.parent == parent)
    ]
