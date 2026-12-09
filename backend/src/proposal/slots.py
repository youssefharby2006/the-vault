"""The core slot catalogue, and the limits on everything the model adds.

This file is the reason the wizard terminates.

The core slots are fixed here, in code. A model may not add one, rename one or
decide one is unnecessary. During discovery it may propose *derived* slots, the
follow-up questions a particular brief earns ("you mentioned migrating 40
pipelines, does historical deal data come too"), and those are what make the
wizard useful on an unusual project. They are also where an endless
conversation would come from, so three things bound them:

  1. a derived slot never gates the plan, only core slots do
  2. derived slots are capped, by the constants below rather than by a prompt
  3. one question batch per user turn, never a chain

Which gives the bound worth writing down:

    The wizard is ready to plan when every required core slot is answered or
    deferred. Required core slots are a fixed list. Derived slots never gate
    and are capped. So the number of turns is bounded by
    len(REQUIRED core slots) + MAX_DERIVED_TOTAL, and the user can move to the
    plan at any point regardless. There is no state in which it asks forever.

That is what keeps this a fixed flow with model-chosen content inside it rather
than an agent, per FR-16.

One general proposal structure for v1. No proposal types: which sections a
proposal gets is answered by which facts exist, not by a category chosen up
front. See ADR-002.
"""

from __future__ import annotations

from proposal.model import Slot

# Caps on what discovery may add. Constants, not instructions in a prompt: a
# limit a model is asked to respect is a limit that fails silently.
MAX_DERIVED_TOTAL = 8
MAX_DERIVED_PER_CORE = 3
MAX_DERIVED_PER_TURN = 2


# The eleven. `required` decides what blocks the plan; `commitment` decides
# what a client can hold the firm to, and therefore what the plan screen
# emphasises; `draftable` decides whether Vault may propose an answer when the
# consultant does not have one.
#
# Everything is draftable except the three Vault cannot know:
#
#   client, objective, current_situation   facts about the client. Producing
#                                          them is not drafting, it is
#                                          inventing, and no amount of
#                                          research can check them.
#
# Everything else, including pricing, is drafted under the same gate: the
# consultant was asked, did not answer, and pressed the button; the draft is
# checked against internal and public evidence; and the result lands as
# model_assumed, which does not leave until a person has read it.
#
# Assumptions, exclusions and success criteria are deliberately not required.
# Blocking on them makes the wizard tedious and consultants will type anything
# to get past it; saying nothing about them loses exactly the risk the
# completeness check exists to raise. Not required, warned at the gate.
CORE_SLOTS: tuple[Slot, ...] = (
    Slot(
        slot_id="client",
        label="Client",
        required=True,
        question="Who is this proposal for?",
        hint="The company, and who inside it will read this.",
    ),
    Slot(
        slot_id="objective",
        label="Objective",
        required=True,
        question="What is the client trying to achieve?",
        hint="The outcome they want, in their words rather than ours.",
    ),
    Slot(
        slot_id="current_situation",
        label="Current situation",
        required=True,
        question="What does their setup look like today?",
        hint="What exists now, and what about it is not working.",
    ),
    Slot(
        slot_id="proposed_solution",
        draftable=True,
        label="Proposed solution",
        required=True,
        question="What are we proposing to do about it?",
        hint="The approach, at the level a client would describe it.",
    ),
    Slot(
        slot_id="scope",
        draftable=True,
        label="Scope",
        required=True,
        commitment=True,
        question="What is included in the engagement?",
        hint="Hubs, integrations, migrations, workshops. Be specific.",
    ),
    Slot(
        slot_id="deliverables",
        draftable=True,
        label="Deliverables",
        required=True,
        commitment=True,
        question="What does the client actually receive?",
        hint="Things that can be handed over and signed off.",
    ),
    Slot(
        slot_id="timeline",
        draftable=True,
        label="Timeline",
        required=True,
        commitment=True,
        question="How long will it take, and in what phases?",
        hint="Duration and the milestones inside it.",
    ),
    Slot(
        slot_id="pricing",
        draftable=True,
        label="Pricing",
        required=True,
        commitment=True,
        question="How is this priced?",
        hint="Model and amount. Leave it for later if a partner decides it.",
    ),
    Slot(
        slot_id="assumptions",
        draftable=True,
        label="Assumptions",
        commitment=True,
        question="What are we assuming to be true?",
        hint="Client availability, data quality, access, existing licences.",
    ),
    Slot(
        slot_id="exclusions",
        draftable=True,
        label="Out of scope",
        commitment=True,
        question="What is explicitly not included?",
        hint="The list that stops a fixed-price engagement overrunning.",
    ),
    Slot(
        slot_id="success_criteria",
        draftable=True,
        label="Success criteria",
        question="How will we both know this worked?",
        hint="What the client measures, not what we deliver.",
    ),
)

CORE_SLOT_IDS = frozenset(slot.slot_id for slot in CORE_SLOTS)

# Slots the completeness check warns about when they are still empty. Not
# blocking, but silence about a missing exclusions list is how a fixed-price
# engagement overruns.
RECOMMENDED_SLOT_IDS = frozenset(
    slot.slot_id for slot in CORE_SLOTS if not slot.required
)


def core_slot(slot_id: str) -> Slot | None:
    """The catalogue entry for `slot_id`, or None if it is not a core slot."""
    for slot in CORE_SLOTS:
        if slot.slot_id == slot_id:
            return slot
    return None


def initial_slots() -> list[Slot]:
    """A fresh set of core slots for a new proposal.

    A copy rather than the catalogue itself, because a slot carries the
    person's `override` decision and the module-level tuple must not acquire
    one proposal's state.
    """
    return list(CORE_SLOTS)


def is_draftable(slot_id: str) -> bool:
    """Whether Vault may propose an answer for this slot.

    Read from the catalogue, never from a request. It is a capability, and a
    client that could grant itself one would be able to have a price drafted.
    """
    slot = core_slot(slot_id)
    return slot.draftable if slot is not None else False


def is_commitment(slot_id: str) -> bool:
    """Whether a client can hold the firm to this.

    Read from the catalogue, never from whatever produced the value. Whether a
    timeline is binding is a property of timelines, and a model should not get
    a vote on it.
    """
    slot = core_slot(slot_id)
    return slot.commitment if slot is not None else False
