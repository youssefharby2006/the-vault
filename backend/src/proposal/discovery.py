"""One turn of the wizard.

A turn is: read what the consultant just said, record what it settles, and
decide what to ask next. One Claude call does both halves, because they are one
piece of reasoning. The follow-up worth asking is almost always earned by the
answer that just arrived, so a stage that chose questions without having read
the answer would be choosing them blind, and it would cost a second call on a
machine where a call is the expensive thing.

The shape of a turn, in order:

    seed     the registry with every literal already known confidential
    sanitize the ledger and the new message, one detector pass over all of it
    ask      one Claude call, extract and question together
    enforce  budgets and references, in code, in the parser
    restore  real names back into everything the consultant will read
    fold     the accepted results into a new state

Two properties this module is responsible for.

**Nothing leaves in the clear.** The ledger holds real names because that is
what a person reads. Every one of them is replaced before the prompt is built
and put back after the response is parsed, inside one request, so the mapping
never outlives the call that made it.

**The model proposes and the code decides.** Which slots may be asked about is
computed here, not chosen by the model. Whether a follow-up is allowed is
decided by the parser against budgets in code. The model phrases things.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field, replace

from claude.interface import ClaudeClient
from claude.model import ClaudeRequest
from config import CLAUDE_TIMEOUT_SECONDS
from LLM.interface import ModelServer
from proposal.ledger import slot_status, upsert_all
from proposal.model import (
    KnownEntity,
    ProposalState,
    Question,
    Slot,
)
from proposal.parser import DiscoveryParser, DiscoveryTurn
from proposal.prompts import build_discovery_prompt
from sanitize.detector import SemanticDetector
from sanitize.model import KIND_PREFIXES, Entity
from sanitize.registry import EntityRegistry
from sanitize.service import SanitizationService
from timing import elapsed_ms, log_timing, timed

log = logging.getLogger(__name__)

PARSE_ATTEMPTS = 2


@dataclass
class TurnResult:
    """The new state, and what to say to the consultant.

    `questions` is also on the state as `pending_questions`; it is repeated
    here because it is what the caller renders, and reaching into the state for
    it every time invites the two to drift.
    """

    state: ProposalState
    questions: list[Question] = field(default_factory=list)
    dropped: dict[str, int] = field(default_factory=dict)


def askable_slots(state: ProposalState) -> list[Slot]:
    """Which slots the wizard may ask about right now.

    Computed here rather than left to the model, and ordered so the required
    work comes first. A wizard that asks about success criteria before it knows
    who the client is feels like it is not listening.

    Deferred and dismissed slots are excluded: the consultant already decided,
    and asking again is how a tool loses trust.
    """
    open_slots = [
        slot
        for slot in state.slots
        if slot_status(slot, state.facts) == "empty"
    ]

    return sorted(
        open_slots,
        key=lambda slot: (
            # Required core slots first, then follow-ups (which are attached to
            # something the consultant just said and so are topical), then the
            # recommended ones.
            0 if slot.required else (1 if slot.kind == "derived" else 2),
            _catalogue_position(state, slot),
        ),
    )


def _catalogue_position(state: ProposalState, slot: Slot) -> int:
    for index, candidate in enumerate(state.slots):
        if candidate.slot_id == slot.slot_id:
            return index
    return len(state.slots)


class DiscoveryService:
    """Runs one wizard turn.

    `sanitizer_model_server` MUST be local. This is the component that reads
    the consultant's raw words, so a hosted backend here would defeat the
    exercise. See ProposalService for the same rule at intake.
    """

    def __init__(
        self,
        client: ClaudeClient,
        sanitizer_model_server: ModelServer,
        parser: DiscoveryParser | None = None,
        detector: SemanticDetector | None = None,
    ):
        self._client = client
        self._sanitizer_model_server = sanitizer_model_server
        self._parser = parser or DiscoveryParser()
        self._detector = detector

    async def take_turn(
        self,
        state: ProposalState,
        message: str = "",
    ) -> TurnResult:
        started = time.perf_counter()
        askable = askable_slots(state)

        registry = EntityRegistry()
        sanitizer = SanitizationService(
            model_server=self._sanitizer_model_server,
            registry=registry,
            detector=self._detector,
        )

        # Monotonic confidentiality. A literal that was confidential on turn
        # one stays confidential on turn five even if the detector has an off
        # day, because the decision is carried rather than re-derived.
        sanitizer.seed(
            [
                Entity(text=known.text, kind=known.kind, source="carried")
                for known in state.known_entities
            ]
        )

        with timed(
            "discovery_turn",
            turn=state.turn + 1,
            facts_in=len(state.facts),
            askable=len(askable),
            message_chars=len(message),
        ) as line:
            safe_state, safe_message = await self._sanitize_turn(
                sanitizer, state, message
            )

            turn = await self._ask(safe_state, safe_message, askable)

            line["facts_found"] = len(turn.facts)
            line["questions"] = len(turn.questions)
            line["follow_ups"] = len(turn.follow_ups)
            line["dropped"] = sum(turn.dropped.values())

        if turn.dropped:
            # Counts and reasons only. Every one of these is a rule doing its
            # job, and a pattern in them is the signal that a prompt or a
            # budget needs looking at.
            log.info("discovery dropped %s", turn.dropped)

        restored = _restore_turn(turn, registry)

        log_timing(
            "stage",
            stage="discovery",
            total_ms=elapsed_ms(started),
            turn=state.turn + 1,
            facts_found=len(restored.facts),
            questions=len(restored.questions),
            follow_ups=len(restored.follow_ups),
            entities=len(registry),
            status="ok",
        )

        return TurnResult(
            state=_fold(state, restored, registry),
            questions=restored.questions,
            dropped=restored.dropped,
        )

    async def _sanitize_turn(
        self,
        sanitizer: SanitizationService,
        state: ProposalState,
        message: str,
    ) -> tuple[ProposalState, str]:
        """Replace every real name in the ledger and the message at once.

        One detector pass over everything, rather than one per value. That is
        faster, and it is also better detection: a client named in full in one
        fact and by its short form in another is one entity when the detector
        sees both together.
        """
        values = [fact.value for fact in state.facts]

        with timed(
            "sanitize_turn",
            facts=len(values),
            chars=sum(len(value) for value in values) + len(message),
        ) as line:
            # Sanitization is a blocking local-model call. Off the event
            # loop, or every other in-flight request stalls behind it.
            cleaned = await asyncio.to_thread(
                sanitizer.sanitize_many,
                [*values, message],
                label=f"proposal {state.proposal_id}",
            )
            line["entities"] = len(sanitizer.registry)

        *fact_values, safe_message = cleaned

        safe_facts = [
            replace(fact, value=value)
            for fact, value in zip(state.facts, fact_values)
        ]

        return replace(state, facts=safe_facts), safe_message

    async def _ask(
        self,
        state: ProposalState,
        message: str,
        askable: list[Slot],
    ) -> DiscoveryTurn:
        prompt = build_discovery_prompt(state, message, askable)
        request = ClaudeRequest(prompt, "discovery", CLAUDE_TIMEOUT_SECONDS)

        for attempt in range(PARSE_ATTEMPTS):
            response = await self._client.run(request)

            if not response.success:
                raise RuntimeError(
                    response.error or "Claude discovery turn failed."
                )

            try:
                return self._parser.parse(response.text, state, askable=askable)
            except ValueError:
                if attempt == PARSE_ATTEMPTS - 1:
                    raise

        raise RuntimeError("Discovery retry loop exited unexpectedly.")


def _restore_turn(turn: DiscoveryTurn, registry: EntityRegistry) -> DiscoveryTurn:
    """Real names back into everything a person will read.

    Here rather than later, because a discovery turn's output goes straight
    into the state the browser holds, and that state is the thing the
    consultant reads. Nothing further is sent to a model from this request.
    """
    return DiscoveryTurn(
        facts=[
            replace(fact, value=registry.restore(fact.value))
            for fact in turn.facts
        ],
        questions=[
            Question(slot_id=question.slot_id, text=registry.restore(question.text))
            for question in turn.questions
        ],
        follow_ups=[
            replace(
                slot,
                label=registry.restore(slot.label),
                question=registry.restore(slot.question),
            )
            for slot in turn.follow_ups
        ],
        dropped=turn.dropped,
    )


def _fold(
    state: ProposalState,
    turn: DiscoveryTurn,
    registry: EntityRegistry,
) -> ProposalState:
    """The state after the turn.

    Facts are upserted rather than appended, so a consultant restating the same
    thing updates one entry instead of growing the ledger. Follow-ups are added
    to the checklist. `known_entities` grows and never shrinks.
    """
    asked_now = {question.slot_id for question in turn.questions}

    return replace(
        state,
        turn=state.turn + 1,
        slots=[
            # `asked` only ever becomes true. It records that the consultant
            # had a chance at this slot, which is the precondition for Vault
            # drafting it, and a slot asked on turn two is still asked on
            # turn six.
            replace(slot, asked=True) if slot.slot_id in asked_now else slot
            for slot in [*state.slots, *turn.follow_ups]
        ],
        facts=upsert_all(state.facts, turn.facts),
        known_entities=_merge_entities(state.known_entities, registry),
        pending_questions=list(turn.questions),
    )


def _merge_entities(
    known: list[KnownEntity],
    registry: EntityRegistry,
) -> list[KnownEntity]:
    """Everything confidential so far, plus whatever this turn found.

    Only the parents are carried, not the sub-tokens the registry expands them
    into: re-seeding "Northwind Traders" regenerates "Northwind" on its own,
    and carrying both would grow the list without adding coverage.
    """
    merged = {entity.text: entity for entity in known}

    for entity in entities_from_registry(registry):
        merged.setdefault(entity.text, entity)

    return list(merged.values())


def entities_from_registry(registry: EntityRegistry) -> list[KnownEntity]:
    """What a request established as confidential, in carryable form.

    Shared with the API layer, which needs the same list after reading a brief.
    Only the parents are returned, not the sub-tokens the registry expands them
    into: re-seeding "Northwind Traders" regenerates "Northwind" on its own.
    """
    return [
        KnownEntity(text=original, kind=_kind_from(placeholder))
        for placeholder, original in registry.placeholders.items()
    ]


# CLIENT -> client, PERSON -> person, and so on. Inverted once at import so
# the kind survives a round trip through the registry, which stores the
# placeholder rather than the kind that produced it.
_KIND_BY_PREFIX = {prefix: kind for kind, prefix in KIND_PREFIXES.items()}


def _kind_from(placeholder: str) -> str:
    """The entity kind a placeholder was minted for.

    Kept accurate because re-seeding on the next turn uses it, and a client
    re-seeded as an "identifier" would be replaced but numbered under the wrong
    prefix, which makes a transcript harder to read for no benefit.
    """
    prefix = placeholder.strip("[]").rsplit("_", 1)[0]
    return _KIND_BY_PREFIX.get(prefix, "client")
