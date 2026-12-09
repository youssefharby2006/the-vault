"""The proposal state on the wire.

The server holds nothing between turns, so this module is the contract: the
browser keeps a `ProposalState` and sends it whole with every request. That
makes serialization load-bearing rather than incidental, and it makes reading
it defensive by necessity. What arrives is user-controlled input, not a
trusted snapshot of something the server produced.

Three rules for reading:

  **Nothing structural is trusted.** A slot claiming to be core, or required,
  or to have a commitment flag, is a slot claiming a privilege. Core slots are
  rebuilt from the catalogue in code and only their `override` survives from
  the wire. Derived slots keep their text but never their `required` flag.

  **Every commitment flag is recomputed.** A client that flipped
  `commitment: false` on the pricing fact would walk straight through the
  export gate. So the flag is read from the slot catalogue on the way in, the
  same as it is on the way out.

  **A malformed entry is dropped, not repaired.** The wizard asks again, which
  is the whole point of the wizard.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from proposal.export import ExportSection
from proposal.ledger import make_fact
from proposal.model import (
    BriefRef,
    Fact,
    KnownEntity,
    ProposalState,
    Question,
    Slot,
)
from proposal.slots import (
    CORE_SLOTS,
    MAX_DERIVED_TOTAL,
    core_slot,
    is_commitment,
    is_draftable,
)
from review.model import DocumentFailure
from proposal.sections import BY_ID

VALID_ORIGINS = {"from_document", "from_user", "from_vault", "model_assumed"}
VALID_OVERRIDES = {"deferred", "dismissed"}


def state_to_dict(state: ProposalState) -> dict[str, Any]:
    return {
        "proposal_id": state.proposal_id,
        "turn": state.turn,
        "slots": [
            {
                "slot_id": slot.slot_id,
                "label": slot.label,
                "kind": slot.kind,
                "required": slot.required,
                "commitment": slot.commitment,
                "question": slot.question,
                "hint": slot.hint,
                "parent": slot.parent,
                "prompted_by": slot.prompted_by,
                "override": slot.override,
                "draftable": slot.draftable,
                "asked": slot.asked,
            }
            for slot in state.slots
        ],
        "facts": [
            {
                "fact_id": fact.fact_id,
                "slot_id": fact.slot_id,
                "value": fact.value,
                "origin": fact.origin,
                "evidence": fact.evidence,
                "confirmed": fact.confirmed,
                "commitment": fact.commitment,
            }
            for fact in state.facts
        ],
        "brief": [
            {
                "document_id": ref.document_id,
                "name": ref.name,
                "file_type": ref.file_type,
                "segments": ref.segments,
                "facts_found": ref.facts_found,
            }
            for ref in state.brief
        ],
        "failures": [
            {
                "name": failure.name,
                "stage": failure.stage,
                "error": failure.error,
            }
            for failure in state.failures
        ],
        # Real names, and the browser already holds them in the fact values
        # above. Sent back so the next turn can seed the registry with them and
        # keep confidentiality monotonic. See KnownEntity.
        "known_entities": [
            {"text": entity.text, "kind": entity.kind}
            for entity in state.known_entities
        ],
        "pending_questions": [
            {"slot_id": question.slot_id, "text": question.text}
            for question in state.pending_questions
        ],
    }


def state_from_dict(raw: Any) -> ProposalState:
    """Rebuild a state from what a client sent. Trusts as little as possible."""
    if not isinstance(raw, dict):
        raise ValueError("The proposal state must be an object.")

    proposal_id = raw.get("proposal_id")
    if not isinstance(proposal_id, str) or not proposal_id.strip():
        raise ValueError("The proposal state must carry a proposal_id.")

    turn = raw.get("turn")
    if not isinstance(turn, int) or isinstance(turn, bool) or turn < 0:
        turn = 0

    slots = _read_slots(raw.get("slots"))
    known_ids = {slot.slot_id for slot in slots}

    return ProposalState(
        proposal_id=proposal_id.strip(),
        turn=turn,
        slots=slots,
        facts=_read_facts(raw.get("facts"), known_ids),
        brief=_read_brief(raw.get("brief")),
        failures=_read_failures(raw.get("failures")),
        known_entities=_read_entities(raw.get("known_entities")),
        pending_questions=_read_questions(
            raw.get("pending_questions"), known_ids
        ),
    )


def _read_slots(raw: Any) -> list[Slot]:
    """Core slots come from the catalogue. Only decisions survive the wire.

    A client cannot add a core slot, remove one, change what is required, or
    change what binds the firm. It can say that the consultant deferred or
    dismissed something, because that is a decision a person made in the
    browser.
    """
    entries = raw if isinstance(raw, list) else []
    by_id: dict[str, dict] = {
        entry["slot_id"]: entry
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("slot_id"), str)
    }

    slots: list[Slot] = []

    for template in CORE_SLOTS:
        sent = by_id.get(template.slot_id, {})
        override = sent.get("override")

        slots.append(
            replace(
                template,
                # A decision the person made in the browser.
                override=override if override in VALID_OVERRIDES else None,
                # Conversation history, not a privilege: it records that the
                # wizard put the question. `draftable` is deliberately absent
                # here and comes from the template, because that one IS a
                # privilege and a client granting itself one could have a price
                # drafted.
                asked=sent.get("asked") is True,
            )
        )

    taken = {slot.slot_id for slot in slots}

    for entry in entries:
        derived = _read_derived_slot(entry)

        if derived is None or derived.slot_id in taken:
            continue

        # The budget applies to what arrives as well as to what is generated.
        # Enforcing it only at generation would let a client send back fifty
        # follow-ups and re-open the bound the whole design rests on.
        if len(taken) - len(CORE_SLOTS) >= MAX_DERIVED_TOTAL:
            break

        taken.add(derived.slot_id)
        slots.append(derived)

    return slots


def _read_derived_slot(entry: Any) -> Slot | None:
    if not isinstance(entry, dict):
        return None
    if entry.get("kind") != "derived":
        return None

    slot_id = entry.get("slot_id")
    parent = entry.get("parent")
    question = entry.get("question")

    if not isinstance(slot_id, str) or not slot_id.strip():
        return None
    if core_slot(slot_id) is not None:
        # A derived slot may not shadow a core one.
        return None
    if core_slot(parent) is None:
        return None
    if not isinstance(question, str) or not question.strip():
        return None

    label = entry.get("label")
    override = entry.get("override")
    prompted_by = entry.get("prompted_by")

    return Slot(
        slot_id=slot_id.strip(),
        label=label.strip() if isinstance(label, str) and label.strip() else slot_id,
        kind="derived",
        # Never, whatever the wire says. This is the property that bounds the
        # wizard, and it is not a client's to change.
        required=False,
        commitment=is_commitment(parent),
        question=question.strip(),
        parent=parent,
        prompted_by=prompted_by if isinstance(prompted_by, str) else None,
        override=override if override in VALID_OVERRIDES else None,
        # A follow-up hangs off a core slot and inherits whether that slot may
        # be drafted, the same way it inherits the commitment flag.
        draftable=is_draftable(parent),
        asked=entry.get("asked") is True,
    )


def _read_facts(raw: Any, known_ids: set[str]) -> list[Fact]:
    entries = raw if isinstance(raw, list) else []
    facts: list[Fact] = []
    seen: set[str] = set()

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        slot_id = entry.get("slot_id")
        value = entry.get("value")
        origin = entry.get("origin")

        if not isinstance(slot_id, str) or slot_id not in known_ids:
            continue
        if not isinstance(value, str) or not value.strip():
            continue
        if origin not in VALID_ORIGINS:
            continue

        evidence = entry.get("evidence")

        # Rebuilt rather than trusted: the id comes from the content and the
        # commitment flag from the catalogue, so neither is a client's to set.
        fact = make_fact(
            slot_id,
            value,
            origin,
            evidence=evidence if isinstance(evidence, str) else None,
            confirmed=entry.get("confirmed") is True,
        )

        if fact.fact_id in seen:
            continue

        seen.add(fact.fact_id)
        facts.append(fact)

    return facts


def _read_brief(raw: Any) -> list[BriefRef]:
    entries = raw if isinstance(raw, list) else []
    refs: list[BriefRef] = []

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        document_id = entry.get("document_id")
        name = entry.get("name")
        if not isinstance(document_id, str) or not isinstance(name, str):
            continue

        refs.append(
            BriefRef(
                document_id=document_id,
                name=name,
                file_type=entry.get("file_type")
                if isinstance(entry.get("file_type"), str)
                else "",
                segments=_int(entry.get("segments")),
                facts_found=_int(entry.get("facts_found")),
            )
        )

    return refs


def _read_failures(raw: Any) -> list[DocumentFailure]:
    entries = raw if isinstance(raw, list) else []
    failures: list[DocumentFailure] = []

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str):
            continue

        failures.append(
            DocumentFailure(
                name=name,
                stage=entry.get("stage")
                if isinstance(entry.get("stage"), str)
                else "unknown",
                error=entry.get("error")
                if isinstance(entry.get("error"), str)
                else "",
            )
        )

    return failures


def _read_entities(raw: Any) -> list[KnownEntity]:
    entries = raw if isinstance(raw, list) else []
    entities: list[KnownEntity] = []
    seen: set[str] = set()

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        text = entry.get("text")
        if not isinstance(text, str) or not text.strip() or text in seen:
            continue

        seen.add(text)
        entities.append(
            KnownEntity(
                text=text,
                kind=entry.get("kind")
                if isinstance(entry.get("kind"), str)
                else "client",
            )
        )

    return entities


def _read_questions(raw: Any, known_ids: set[str]) -> list[Question]:
    entries = raw if isinstance(raw, list) else []
    questions: list[Question] = []

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        slot_id = entry.get("slot_id")
        text = entry.get("text")
        if not isinstance(slot_id, str) or slot_id not in known_ids:
            continue
        if not isinstance(text, str) or not text.strip():
            continue

        questions.append(Question(slot_id=slot_id, text=text.strip()))

    return questions


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def sections_from_dict(raw: Any) -> list[ExportSection]:
    """Written sections on their way back, for export.

    The browser holds the document the same way it holds the state, so this is
    user input for the same reason and read the same way. Two things are taken
    on trust and nothing else: the title, because a consultant may reasonably
    have edited it, and the body, because the body is the document.

    Everything structural comes from the catalogue. A section naming an id that
    does not exist is dropped rather than exported under an invented heading,
    and `number` and `shape` are read from the spec, so a client cannot reorder
    the document or turn a table into prose by editing a payload.

    A failed section is not exportable and never arrives here; one that does is
    dropped, because a section with an error has no body worth printing.
    """
    entries = raw if isinstance(raw, list) else []
    sections: list[ExportSection] = []
    seen: set[str] = set()

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        section_id = entry.get("section_id")
        if not isinstance(section_id, str) or section_id in seen:
            continue

        spec = BY_ID.get(section_id)
        if spec is None:
            continue

        if entry.get("status") not in (None, "ok"):
            continue

        body = entry.get("body")
        if not isinstance(body, str) or not body.strip():
            continue

        title = entry.get("title")
        seen.add(section_id)
        sections.append(
            ExportSection(
                number=spec.number,
                title=title.strip()
                if isinstance(title, str) and title.strip()
                else spec.title,
                shape=spec.shape,
                body=body,
                untraceable=tuple(
                    item
                    for item in (
                        entry.get("untraceable")
                        if isinstance(entry.get("untraceable"), list)
                        else []
                    )
                    if isinstance(item, str)
                ),
            )
        )

    return sections
