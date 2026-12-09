"""Vault proposes an answer, and then checks whether it is true.

The consultant is asked for every slot like normal. When they were asked and
did not answer, they can hand the slot to Vault instead of being stuck on it.
This is the stage that does that, and it is the one place in the whole feature
where a model originates content rather than reorganising it. So it is the
place with the most machinery around it.

    refuse unless the slot is draftable, asked, and unanswered
    draft      one Claude call: statements, plus the claims they rest on
    research   each claim through ResearchService, internal then public
    reconcile  one Claude call: supported, contradicted or unsettled
    drop       any statement resting on a contradicted claim
    refuse     if nothing survives
    land       what is left, as model_assumed with its citation

Four properties this module is responsible for.

**It answers a question that was asked.** Never a slot nobody was offered.
Drafting a scope out of nowhere is the wizard writing the proposal and telling
the consultant afterwards. `ledger.draftable_slots` is the gate and it is
checked here, not assumed by the caller.

**Its claims are checked, not asserted.** A drafted statement is the model's
proposal, but the facts it depends on are grounded through the same research
path the reviewer uses. A statement resting on evidence that contradicts it is
dropped. One resting on a claim nothing settles is kept and marked, because
"we think this is true and could not confirm it" is honest and useful, while
silently asserting it is neither.

**Refusing is a real outcome.** When research knocks out the core of a draft,
`refused` is set, the slot stays open, and the wizard says so. A weaker
proposal that does not admit it is weaker is exactly what a reviewer is least
likely to catch.

**Nothing it produces can leave unread.** Every fact lands as `model_assumed`,
which blocks export until a person confirms it. The consultant reviews a
draft; they do not inherit one.

Sanitization is the same as everywhere else: the ledger goes out in
placeholders, research queries go through `external_gate` which fails closed,
and real names are restored once, here, before the state reaches the browser.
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
from LLM.model import Evidence
from proposal.ledger import draftable_slots, make_fact, upsert_all
from proposal.model import Fact, ProposalState, Slot
from proposal.parser import DraftParser, DraftedClaim, DraftedStatement
from proposal.prompts import build_draft_prompt, build_reconcile_prompt
from review.model import InformationNeed
from sanitize.detector import SemanticDetector
from sanitize.model import Entity
from sanitize.registry import EntityRegistry
from sanitize.service import SanitizationService
from timing import elapsed_ms, log_timing, timed

log = logging.getLogger(__name__)

PARSE_ATTEMPTS = 2

# How many claims one draft may put through research. Each one costs an
# internal retrieval, a Claude evaluation and possibly a public search, so this
# is the difference between a stage that takes a minute and one that takes ten.
# A draft resting on more than four checkable claims is usually a draft that
# has wandered past the slot it was asked about.
MAX_DRAFT_CLAIMS = 4


class NotDraftable(Exception):
    """The slot cannot be drafted right now, and the reason is the message.

    Raised rather than returned because it is a caller error: the API knows
    which slots are draftable, because it publishes the list.
    """


@dataclass
class DraftResult:
    """What drafting one slot produced.

    `refused` is set when nothing usable survived, and then `facts` is empty
    and the slot stays open. That is a real outcome rather than a failure: the
    stage looked, and what it found does not support a proposal.
    """

    slot_id: str
    facts: list[Fact] = field(default_factory=list)
    claims: list[DraftedClaim] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    unsettled: list[str] = field(default_factory=list)
    refused: str | None = None


class DraftService:
    """Drafts one slot and checks it.

    `research_service` is the reviewer's, unchanged: internal retrieval, a
    fail-closed gate on anything leaving the building, then public search. The
    point of reusing it is that the sanitization decisions have already been
    made and argued about once.

    `sanitizer_model_server` MUST be local, for the same reason it must be
    everywhere else: this reads the raw ledger.
    """

    def __init__(
        self,
        client: ClaudeClient,
        sanitizer_model_server: ModelServer,
        research_service,
        parser: DraftParser | None = None,
        detector: SemanticDetector | None = None,
    ):
        self._client = client
        self._sanitizer_model_server = sanitizer_model_server
        self._research = research_service
        self._parser = parser or DraftParser()
        self._detector = detector

    async def draft(self, state: ProposalState, slot_id: str) -> tuple[
        ProposalState, DraftResult
    ]:
        slot = self._gate(state, slot_id)

        started = time.perf_counter()

        registry = EntityRegistry()
        sanitizer = SanitizationService(
            model_server=self._sanitizer_model_server,
            registry=registry,
            detector=self._detector,
        )
        sanitizer.seed(
            [
                Entity(text=known.text, kind=known.kind, source="carried")
                for known in state.known_entities
            ]
        )

        with timed(
            "draft_slot",
            slot_id=slot_id,
            facts_in=len(state.facts),
        ) as line:
            safe_state = await self._sanitize(sanitizer, state)

            statements, claims = await self._propose(safe_state, slot)
            line["statements"] = len(statements)
            line["claims"] = len(claims)

            checked, evidence = await self._check(claims)
            line["checked"] = len(checked)

            result = _settle(slot_id, statements, checked, evidence)
            line["kept"] = len(result.facts)
            line["refused"] = result.refused is not None

        restored = _restore(result, registry)

        log_timing(
            "stage",
            stage="draft",
            total_ms=elapsed_ms(started),
            slot_id=slot_id,
            statements=len(statements),
            claims=len(checked),
            kept=len(restored.facts),
            unsettled=len(restored.unsettled),
            status="refused" if restored.refused else "ok",
        )

        if restored.refused:
            # Nothing lands. The slot stays open and the wizard says why.
            return state, restored

        return (
            replace(state, facts=upsert_all(state.facts, restored.facts)),
            restored,
        )

    # ------------------------------------------------------------------ gate

    @staticmethod
    def _gate(state: ProposalState, slot_id: str) -> Slot:
        """The precondition, checked here rather than trusted from the caller.

        Three ways to fail, and each gets its own message, because "you cannot
        draft that" is unhelpful when the reason is "nobody has been asked
        yet".
        """
        allowed = {slot.slot_id: slot for slot in draftable_slots(state)}

        if slot_id in allowed:
            return allowed[slot_id]

        known = {slot.slot_id: slot for slot in state.slots}

        if slot_id not in known:
            raise NotDraftable(f"There is no slot called {slot_id!r}.")

        slot = known[slot_id]

        if not slot.draftable:
            raise NotDraftable(
                f"{slot.label} is something only you can answer. It is a fact "
                "about the client rather than a judgement about the work."
            )

        if not slot.asked:
            raise NotDraftable(
                f"{slot.label} has not been asked about yet. Vault drafts an "
                "answer to a question you were given and did not answer."
            )

        raise NotDraftable(f"{slot.label} already has an answer.")

    # ------------------------------------------------------------- the draft

    async def _sanitize(
        self,
        sanitizer: SanitizationService,
        state: ProposalState,
    ) -> ProposalState:
        values = [fact.value for fact in state.facts]

        if not values:
            return state

        with timed("sanitize_draft", facts=len(values)) as line:
            cleaned = await asyncio.to_thread(
                sanitizer.sanitize_many,
                values,
                label=f"proposal {state.proposal_id}",
            )
            line["entities"] = len(sanitizer.registry)

        return replace(
            state,
            facts=[
                replace(fact, value=value)
                for fact, value in zip(state.facts, cleaned)
            ],
        )

    async def _propose(
        self,
        state: ProposalState,
        slot: Slot,
    ) -> tuple[list[DraftedStatement], list[DraftedClaim]]:
        request = ClaudeRequest(
            build_draft_prompt(state, slot, MAX_DRAFT_CLAIMS),
            "proposal_draft",
            CLAUDE_TIMEOUT_SECONDS,
        )

        for attempt in range(PARSE_ATTEMPTS):
            response = await self._client.run(request)

            if not response.success:
                raise RuntimeError(response.error or "Claude drafting failed.")

            try:
                return self._parser.parse_draft(
                    response.text, slot, MAX_DRAFT_CLAIMS
                )
            except ValueError:
                if attempt == PARSE_ATTEMPTS - 1:
                    raise

        raise RuntimeError("Draft retry loop exited unexpectedly.")

    # ---------------------------------------------------------- the checking

    async def _check(
        self,
        claims: list[DraftedClaim],
    ) -> tuple[list[DraftedClaim], list[Evidence]]:
        """Put every claim through research, then judge it against what came
        back.

        Claims are researched concurrently; `ResearchService` holds its own
        semaphore over retrieval and the Claude process manager holds the one
        over Claude, so nothing here needs to second-guess either.
        """
        if not claims:
            return [], []

        results = await asyncio.gather(
            *(self._research.research(_need_for(claim)) for claim in claims),
            return_exceptions=True,
        )

        evidence: list[Evidence] = []
        researched: list[tuple[DraftedClaim, list[Evidence]]] = []

        for claim, result in zip(claims, results):
            if isinstance(result, BaseException):
                # A claim nothing could be found for is unsettled, not false.
                log.warning(
                    "research failed for a drafted claim (%s)",
                    type(result).__name__,
                )
                researched.append((claim, []))
                continue

            researched.append((claim, list(result.evidence)))
            evidence.extend(result.evidence)

        verdicts = await self._reconcile(researched)

        # The evidence travels back onto the claim it was found for. Without
        # this the verdicts are right and the citations are empty, so a
        # supported statement lands saying "unverified".
        found_for = {claim.text: found for claim, found in researched}

        return (
            [
                replace(claim, evidence=found_for.get(claim.text, []))
                for claim in verdicts
            ],
            evidence,
        )

    async def _reconcile(
        self,
        researched: list[tuple[DraftedClaim, list[Evidence]]],
    ) -> list[DraftedClaim]:
        """One call to judge every claim against its evidence.

        A claim with no evidence never reaches the model: nothing found is
        unsettled by definition, and asking a model to rule on an empty
        evidence set is asking it to rule from memory, which is the failure
        this whole stage is built to avoid.
        """
        with_evidence = [
            (claim, found) for claim, found in researched if found
        ]

        settled: dict[str, DraftedClaim] = {
            claim.text: replace(claim, verdict="unsettled")
            for claim, found in researched
            if not found
        }

        if not with_evidence:
            return [settled[claim.text] for claim, _ in researched]

        request = ClaudeRequest(
            build_reconcile_prompt(with_evidence),
            "proposal_reconcile",
            CLAUDE_TIMEOUT_SECONDS,
        )

        for attempt in range(PARSE_ATTEMPTS):
            response = await self._client.run(request)

            if not response.success:
                raise RuntimeError(response.error or "Claude reconcile failed.")

            try:
                judged = self._parser.parse_reconcile(
                    response.text, [claim for claim, _ in with_evidence]
                )
                break
            except ValueError:
                if attempt == PARSE_ATTEMPTS - 1:
                    raise
        else:  # pragma: no cover - the loop always breaks or raises
            raise RuntimeError("Reconcile retry loop exited unexpectedly.")

        for claim, judgement in zip(
            [claim for claim, _ in with_evidence], judged
        ):
            settled[claim.text] = judgement

        return [settled[claim.text] for claim, _ in researched]


def _need_for(claim: DraftedClaim) -> InformationNeed:
    """A drafted claim, as something the research service can look up.

    `research_query` carries the public form of the claim. The drafting prompt
    is told to write claims that are checkable without naming the client, and
    `external_gate` refuses anything that still is not, so a claim that cannot
    be asked publicly is checked internally and then left unsettled rather
    than leaking.
    """
    return InformationNeed(
        question=claim.text,
        why="A drafted statement depends on this being true.",
        research_query=claim.query,
    )


def _settle(
    slot_id: str,
    statements: list[DraftedStatement],
    claims: list[DraftedClaim],
    evidence: list[Evidence],
) -> DraftResult:
    """Keep what survived, drop what did not, and say which was which."""
    by_text = {claim.text: claim for claim in claims}

    kept: list[Fact] = []
    unsettled: list[str] = []

    for statement in statements:
        rests_on = [
            by_text[text] for text in statement.claims if text in by_text
        ]

        if any(claim.verdict == "contradicted" for claim in rests_on):
            # Evidence says this is not true. Dropping it is the whole point
            # of having looked.
            continue

        shaky = [
            claim.text for claim in rests_on if claim.verdict == "unsettled"
        ]
        unsettled.extend(shaky)

        citation = _citation(rests_on)

        kept.append(
            make_fact(
                slot_id,
                statement.text,
                "model_assumed",
                # A drafted value with a citation is still model_assumed: the
                # citation supports the claim underneath it, not the decision
                # to propose it. The origin is about who chose to say this.
                evidence=citation,
            )
        )

    if not kept:
        return DraftResult(
            slot_id=slot_id,
            claims=claims,
            evidence=evidence,
            refused=(
                "Nothing could be proposed for this that the evidence "
                "supports. The findings are below; this is still yours to "
                "answer."
                if claims
                else "Nothing could be proposed for this from what is known "
                "so far."
            ),
        )

    return DraftResult(
        slot_id=slot_id,
        facts=kept,
        claims=claims,
        evidence=evidence,
        unsettled=list(dict.fromkeys(unsettled)),
    )


def _citation(claims: list[DraftedClaim]) -> str:
    """Where a drafted statement's support came from, in one line.

    The *where* only. Who proposed it is already carried by `origin`, and a
    reader shown "drafted by Vault, drafted by Vault, from ..." learns nothing
    from the repetition.
    """
    sources = {
        item.title or item.url or item.source
        for claim in claims
        for item in claim.evidence
    }

    if not sources:
        return "unverified"

    shown = sorted(sources)[:2]
    more = len(sources) - len(shown)

    return "from " + ", ".join(shown) + (
        f" and {more} more" if more > 0 else ""
    )


def _restore(result: DraftResult, registry: EntityRegistry) -> DraftResult:
    """Real names back, once, before any of this reaches a person."""
    return DraftResult(
        slot_id=result.slot_id,
        facts=[
            replace(fact, value=registry.restore(fact.value))
            for fact in result.facts
        ],
        claims=[
            replace(claim, text=registry.restore(claim.text))
            for claim in result.claims
        ],
        evidence=[
            replace(item, title=registry.restore(item.title or ""))
            for item in result.evidence
        ],
        unsettled=[registry.restore(text) for text in result.unsettled],
        refused=result.refused,
    )
