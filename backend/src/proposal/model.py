"""Types for the proposal builder.

Three ideas, and the first one carries the feature.

**A fact knows where it came from.** Every other surface in The Vault refuses
to assert what it cannot cite. A proposal exists to assert new things, and the
things it asserts are commitments a client can enforce: a price, a date, a
scope boundary. `Fact.origin` and `Fact.evidence` are what make that safe. A
value the model assumed is not the same object as a value the consultant typed,
and the difference is checkable rather than remembered.

**A slot is either core or derived.** Core slots are a fixed list in code and
are the only things that gate the plan. Derived slots are the follow-up
questions a migration-heavy brief earns, and they are capped and non-gating, so
the wizard has a proved upper bound on how long it can run. See slots.py.

**Status is derived, not stored.** A slot is answered when a fact answers it.
Storing that separately would let the two drift, and a checklist that says
"answered" over an empty slot is worse than no checklist. Only the two
decisions a person makes, deferring and dismissing, are recorded.

Nothing here is persisted server-side. The whole state travels with the request
and lives in the browser between turns, which is what lets the sanitization
registry keep dying with each request. See ADR-002.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Literal

from review.model import DocumentFailure

# Where a value came from. The distinction that matters is the last one: a
# value the model supplied on its own is the only kind that can be wrong
# without anybody having said it.
FactOrigin = Literal[
    "from_document",   # read out of an uploaded brief, with a locator
    "from_user",       # the consultant said it
    "from_vault",      # retrieved from internal knowledge, with a citation
    "model_assumed",   # nobody said it; the model filled it in
]

# What a person decided about a slot. Absence means they have not decided.
SlotOverride = Literal["deferred", "dismissed"]

SlotKind = Literal["core", "derived"]

SlotStatus = Literal["empty", "answered", "deferred", "dismissed"]


@dataclass(frozen=True)
class Fact:
    """One piece of information, and the record of where it came from.

    `commitment` is set from the slot catalogue rather than by whatever
    produced the fact. Whether a client can hold us to a timeline is a property
    of timelines, not a judgement to be made per fact and certainly not one to
    be made by a model.
    """

    fact_id: str
    slot_id: str
    value: str
    origin: FactOrigin
    # A locator ("p. 3"), a conversation turn, or a chunk citation. None when
    # the origin genuinely has no address, which is only ever model_assumed.
    evidence: str | None = None
    confirmed: bool = False
    commitment: bool = False

    @property
    def needs_confirmation(self) -> bool:
        """The export gate, stated once.

        Anything the model supplied on its own, that no person has read.

        This used to be narrower: commitments only, on the reasoning that an
        assumed non-commitment was harmless. That reasoning was wrong twice
        over. Tone and section ordering are generation choices and never became
        facts in the first place, so the carve-out protected nothing real. And
        once Vault can draft a proposed solution, the most consequential
        model-supplied value in the whole document sits in a slot that is not
        marked as a commitment, and would have sailed straight through.

        So the rule is the simpler one: a person reads everything the model
        made up, or it does not leave.
        """
        return self.origin == "model_assumed" and not self.confirmed


@dataclass(frozen=True)
class Slot:
    """One thing the proposal needs to know.

    Core slots are seeded from the catalogue in slots.py and are the same for
    every proposal. Derived slots are created during discovery, always under a
    core parent and always citing what prompted them, so a follow-up question
    can be traced back to the answer that earned it.
    """

    slot_id: str
    label: str
    kind: SlotKind = "core"
    # Only core slots are ever required, and only required slots gate the plan.
    required: bool = False
    commitment: bool = False
    # The default question. A derived slot carries the question that was
    # actually generated for it.
    question: str = ""
    # Shown in the checklist under the label. One line, plain.
    hint: str = ""
    # Derived slots only. A core parent, so the checklist stays a tree.
    parent: str | None = None
    # Derived slots only. The fact_id or turn that justified asking. A
    # follow-up that cannot name its trigger is dropped by the parser.
    prompted_by: str | None = None
    # Whether Vault is allowed to draft an answer for this slot when the
    # consultant does not have one. A capability, read from the catalogue and
    # never from a request. See slots.py for which slots have it and why.
    draftable: bool = False
    # Whether the wizard has put a question for this slot to the consultant.
    # Drafting requires it: Vault proposes an answer to a question that was
    # asked and went unanswered, never to one nobody was given a chance at.
    asked: bool = False
    # The two decisions a person can make. Everything else about status is
    # derived from the facts.
    override: SlotOverride | None = None


@dataclass(frozen=True)
class BriefRef:
    """That a brief was uploaded, and what came of it. Not its text.

    The parsed document exists only inside the request that read it. Carrying
    it onward would put a whole RFP into the browser and back over the wire on
    every turn, and there is nothing left to do with it: what the brief settled
    is in the ledger, with a locator each.
    """

    document_id: str
    name: str
    file_type: str
    segments: int = 0
    facts_found: int = 0


@dataclass(frozen=True)
class KnownEntity:
    """A literal already established as confidential in this proposal.

    Carried across turns so the decision is monotonic. Detection runs a local
    model, and a model that finds a client's name on turn one might miss it on
    turn five; seeding the registry with everything already known means a
    literal that has ever been confidential stays confidential for the rest of
    the proposal. It only ever grows.

    This adds no exposure. The fact values sitting beside it in the same state
    already contain these names in the clear, because that is what the
    consultant reads.
    """

    text: str
    kind: str


@dataclass(frozen=True)
class Question:
    """One thing being asked right now, and which slot it fills."""

    slot_id: str
    text: str


def fact_id_for(slot_id: str, value: str) -> str:
    """A stable id for a fact, derived from what it says rather than when.

    Re-extracting the same value from the same brief produces the same id, so
    running intake twice does not duplicate the ledger, and an action taken
    against a fact survives a re-run. Same construction as `document_id_for`.
    """
    digest = hashlib.sha256(
        f"{slot_id}\0{' '.join(value.split())}".encode()
    ).hexdigest()

    return f"fact_{digest[:12]}"


@dataclass(frozen=True)
class ProposalState:
    """Everything one proposal knows, at one moment.

    Held by the client and sent whole with every turn. The server reads it,
    produces a new one, and forgets it. That is what keeps the placeholder
    mapping scoped to a single request, which is the property the whole
    sanitization design rests on.

    Values in here are in the clear. Sanitization happens on the way out to a
    model and restoration on the way back, both inside one request, so nothing
    on this object is ever in placeholder form by the time a person sees it.
    """

    proposal_id: str
    # How many times the consultant has answered. Facts gathered from an answer
    # cite it, so a value can be traced to the moment it was said.
    turn: int = 0
    slots: list[Slot] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    # What was uploaded, if anything. Empty is legitimate: "build from scratch"
    # is one of the two ways in.
    brief: list[BriefRef] = field(default_factory=list)
    failures: list[DocumentFailure] = field(default_factory=list)
    known_entities: list[KnownEntity] = field(default_factory=list)
    # The questions waiting for an answer, in the order they were asked.
    pending_questions: list[Question] = field(default_factory=list)
