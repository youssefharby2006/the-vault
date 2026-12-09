"""Validate what Claude returns for a proposal task.

Strict in the same way `ReviewParser` is, with one deliberate difference in
failure policy that is worth stating plainly.

The reviewer raises on a finding that cites a segment which does not exist,
because a finding with a fabricated location is worse than no finding and the
caller can retry. Extraction is different: it is an optimisation. Everything it
finds, the wizard would otherwise ask for. So a single unusable entry drops
that entry and the rest of the extraction stands, and an extraction that yields
nothing at all is a perfectly good outcome rather than an error.

What still raises is structural: a response that is not JSON, not an object, or
whose `facts` is not a list. Those mean the call did not do what was asked, and
the caller falls back to asking the consultant, which is where the information
was coming from anyway.

Two things are deliberately not taken from the response:

  `commitment`  read from the slot catalogue, so nothing upstream can decide
                that a price is not binding
  `origin`      always from_document here, because that is what this stage is
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field, replace

from claude.parser import ClaudeParser
from LLM.model import Evidence
from proposal.ledger import derived_slots, make_fact
from proposal.model import Fact, ProposalState, Question, Slot
from proposal.slots import (
    CORE_SLOT_IDS,
    MAX_DERIVED_PER_CORE,
    MAX_DERIVED_PER_TURN,
    MAX_DERIVED_TOTAL,
    is_commitment,
)
from review.model import ReviewDocument

# Two to four is what a consultant can answer in one message. More than that
# and the reply starts skipping questions, which costs a turn rather than
# saving one.
MAX_QUESTIONS_PER_TURN = 4

# Any placeholder shape. A research query still carrying one would be refused
# by external_gate, so it is caught here where the reason can be logged.
PLACEHOLDER = re.compile(r"\[\[[A-Z]+_\d+\]\]")

log = logging.getLogger(__name__)


class ProposalParser:
    def __init__(self, base: ClaudeParser | None = None):
        self._base = base or ClaudeParser()

    def parse_fact_extraction(
        self,
        text: str,
        document: ReviewDocument,
        slots: list[Slot],
    ) -> list[Fact]:
        """Facts the brief settles, each anchored to a real segment.

        Every entry must name a slot that exists and a segment that exists.
        Entries that fail either check are dropped and counted, never repaired.
        """
        raw = self._base.parse_json(text)

        entries = raw.get("facts")
        if not isinstance(entries, list):
            raise ValueError("'facts' must be a list.")

        known_slots = {slot.slot_id for slot in slots}
        segment_count = len(document.parsed.segments)

        facts: list[Fact] = []
        dropped = 0

        for entry in entries:
            fact = self._parse_entry(entry, document, known_slots, segment_count)

            if fact is None:
                dropped += 1
                continue

            facts.append(fact)

        if dropped:
            # The document id, never its name: extraction runs on a sanitized
            # copy and the count is the diagnostic, not the content.
            log.info(
                "dropped %d unusable extracted fact(s) from %s",
                dropped,
                document.document_id,
            )

        return facts

    @staticmethod
    def _parse_entry(
        entry: object,
        document: ReviewDocument,
        known_slots: set[str],
        segment_count: int,
    ) -> Fact | None:
        if not isinstance(entry, dict):
            return None

        slot_id = entry.get("slot_id")
        if not isinstance(slot_id, str) or slot_id not in known_slots:
            return None

        value = entry.get("value")
        if not isinstance(value, str) or not value.strip():
            return None

        evidence = _resolve_evidence(
            entry.get("segment_index"), document, segment_count
        )

        # A value with no location is a value nobody can check against the
        # brief. Dropped rather than kept, because the wizard asking the
        # question is a better outcome than an unverifiable answer.
        if evidence is None:
            return None

        return make_fact(
            slot_id,
            value,
            "from_document",
            evidence=evidence,
        )


def _resolve_evidence(
    raw_index: object,
    document: ReviewDocument,
    segment_count: int,
) -> str | None:
    """Turn a claimed segment number into a human location, or nothing.

    Mirrors `ReviewParser._resolve_segment`, and refuses in the same places.
    The document's own locator is used rather than anything the model wrote,
    so an extracted fact points at a place that exists in the file the
    consultant has open.
    """
    # bool is an int in Python, and `true` in JSON must not become segment 1.
    if not isinstance(raw_index, int) or isinstance(raw_index, bool):
        return None

    if segment_count == 0:
        # The document was presented as one unanchored block, so there is no
        # location to resolve to and claiming one would be false.
        return None

    if not 0 <= raw_index < segment_count:
        return None

    return document.parsed.segments[raw_index].locator


@dataclass
class DiscoveryTurn:
    """What one turn of the wizard produced, after validation.

    `dropped` is not decoration. Every count in it is something the model
    proposed and the code refused, and the reasons are the safety rules of the
    feature: a slot that does not exist, a follow-up that could not name what
    prompted it, a budget already spent. They go to the log so a wizard that
    starts behaving oddly can be diagnosed from a trace rather than from a
    transcript.
    """

    facts: list[Fact] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)
    follow_ups: list[Slot] = field(default_factory=list)
    dropped: dict[str, int] = field(default_factory=dict)


class DiscoveryParser:
    """Validate one discovery turn against the state that produced it.

    The model proposes; this decides. Every limit in ADR-002 is applied here,
    in code, rather than asked for in the prompt, because a limit a model is
    asked to respect is a limit that fails silently.
    """

    def __init__(self, base: ClaudeParser | None = None):
        self._base = base or ClaudeParser()

    def parse(
        self,
        text: str,
        state: ProposalState,
        *,
        askable: list[Slot],
    ) -> DiscoveryTurn:
        raw = self._base.parse_json(text)

        dropped: dict[str, int] = {}

        def drop(reason: str) -> None:
            dropped[reason] = dropped.get(reason, 0) + 1

        known_slots = {slot.slot_id for slot in state.slots}
        askable_ids = {slot.slot_id for slot in askable}

        facts = self._parse_facts(raw, state, known_slots, drop)
        questions = self._parse_questions(raw, askable_ids, drop)
        follow_ups = self._parse_follow_ups(raw, state, facts, drop)

        return DiscoveryTurn(
            facts=facts,
            questions=questions,
            follow_ups=follow_ups,
            dropped=dropped,
        )

    # ------------------------------------------------------------------ facts

    @staticmethod
    def _parse_facts(
        raw: dict,
        state: ProposalState,
        known_slots: set[str],
        drop,
    ) -> list[Fact]:
        entries = raw.get("facts")
        if not isinstance(entries, list):
            raise ValueError("'facts' must be a list.")

        facts: list[Fact] = []

        for entry in entries:
            if not isinstance(entry, dict):
                drop("fact_not_an_object")
                continue

            slot_id = entry.get("slot_id")
            if not isinstance(slot_id, str) or slot_id not in known_slots:
                drop("fact_unknown_slot")
                continue

            value = entry.get("value")
            if not isinstance(value, str) or not value.strip():
                drop("fact_empty_value")
                continue

            facts.append(
                make_fact(
                    slot_id,
                    value,
                    "from_user",
                    # The turn is the address. A value can be traced back to
                    # the moment the consultant said it.
                    evidence=f"turn {state.turn + 1}",
                )
            )

        return facts

    # -------------------------------------------------------------- questions

    @staticmethod
    def _parse_questions(
        raw: dict,
        askable_ids: set[str],
        drop,
    ) -> list[Question]:
        entries = raw.get("questions")
        if not isinstance(entries, list):
            raise ValueError("'questions' must be a list.")

        questions: list[Question] = []
        used: set[str] = set()

        for entry in entries:
            if not isinstance(entry, dict):
                drop("question_not_an_object")
                continue

            slot_id = entry.get("slot_id")
            # Asking about a slot that is answered, deferred or does not exist
            # is how a wizard starts feeling broken.
            if not isinstance(slot_id, str) or slot_id not in askable_ids:
                drop("question_unaskable_slot")
                continue

            if slot_id in used:
                drop("question_duplicate_slot")
                continue

            text = entry.get("question")
            if not isinstance(text, str) or not text.strip():
                drop("question_empty")
                continue

            if len(questions) >= MAX_QUESTIONS_PER_TURN:
                drop("question_over_budget")
                continue

            used.add(slot_id)
            questions.append(Question(slot_id=slot_id, text=text.strip()))

        return questions

    # ------------------------------------------------------------- follow-ups

    @staticmethod
    def _parse_follow_ups(
        raw: dict,
        state: ProposalState,
        new_facts: list[Fact],
        drop,
    ) -> list[Slot]:
        entries = raw.get("follow_ups")

        if entries is None:
            return []

        if not isinstance(entries, list):
            raise ValueError("'follow_ups' must be a list or absent.")

        existing_ids = {slot.slot_id for slot in state.slots}
        # A follow-up may cite a fact from the ledger or one gathered this very
        # turn, which is the common case: the answer that just arrived is what
        # earned the question.
        citable = {fact.fact_id for fact in state.facts} | {
            fact.fact_id for fact in new_facts
        }

        already = len(derived_slots(state))
        per_parent: dict[str | None, int] = {}
        for slot in derived_slots(state):
            per_parent[slot.parent] = per_parent.get(slot.parent, 0) + 1

        # Normalised question text, so the same follow-up is not re-proposed
        # under a new id every turn.
        seen_questions = {
            _normalise(slot.question) for slot in state.slots if slot.question
        }

        accepted: list[Slot] = []

        for entry in entries:
            if not isinstance(entry, dict):
                drop("follow_up_not_an_object")
                continue

            slot_id = entry.get("slot_id")
            if not isinstance(slot_id, str) or not slot_id.strip():
                drop("follow_up_no_id")
                continue

            slot_id = slot_id.strip()

            if slot_id in existing_ids:
                drop("follow_up_duplicate_id")
                continue

            parent = entry.get("parent")
            # A parent that is not a core slot would let the checklist grow a
            # branch off a branch, and the tree stops being readable.
            if parent not in CORE_SLOT_IDS:
                drop("follow_up_bad_parent")
                continue

            prompted_by = entry.get("prompted_by")
            # The rule that stops generically interesting questions. A
            # follow-up that cannot name what forced it is not a follow-up.
            if not isinstance(prompted_by, str) or prompted_by not in citable:
                drop("follow_up_unprompted")
                continue

            question = entry.get("question")
            if not isinstance(question, str) or not question.strip():
                drop("follow_up_empty_question")
                continue

            if _normalise(question) in seen_questions:
                drop("follow_up_already_asked")
                continue

            if len(accepted) >= MAX_DERIVED_PER_TURN:
                drop("follow_up_over_turn_budget")
                continue

            if already + len(accepted) >= MAX_DERIVED_TOTAL:
                drop("follow_up_over_total_budget")
                continue

            taken = per_parent.get(parent, 0) + sum(
                1 for slot in accepted if slot.parent == parent
            )
            if taken >= MAX_DERIVED_PER_CORE:
                drop("follow_up_over_parent_budget")
                continue

            label = entry.get("label")

            existing_ids.add(slot_id)
            seen_questions.add(_normalise(question))

            accepted.append(
                Slot(
                    slot_id=slot_id,
                    label=(
                        label.strip()
                        if isinstance(label, str) and label.strip()
                        else slot_id
                    ),
                    kind="derived",
                    # Never required, which is the property that bounds the
                    # wizard. See slots.py.
                    required=False,
                    # A follow-up under a commitment slot is itself about a
                    # commitment, so it inherits the flag from its parent.
                    commitment=is_commitment(parent),
                    question=question.strip(),
                    parent=parent,
                    prompted_by=prompted_by,
                )
            )

        return accepted


def _normalise(text: str) -> str:
    return " ".join(text.lower().split()).rstrip("?.")


# ------------------------------------------------------------------- drafting

# How many statements one drafted slot may contain. A scope is a list; a
# pricing model is a sentence. Four is enough for either and short enough that
# a consultant reads all of them rather than skimming.
MAX_DRAFT_STATEMENTS = 4

VERDICTS = frozenset({"supported", "contradicted", "unsettled"})


@dataclass(frozen=True)
class DraftedClaim:
    """A factual claim a drafted statement rests on, and what checking found.

    `query` is the public form: the claim asked in a way that names no client.
    It is what goes to retrieval and, if the gate allows, to public search. A
    claim that cannot be asked without naming the client gets no query, is
    checked internally only, and ends up unsettled rather than leaking.
    """

    text: str
    query: str | None = None
    verdict: str = "unsettled"
    evidence: list[Evidence] = field(default_factory=list)


@dataclass(frozen=True)
class DraftedStatement:
    """One thing Vault proposes, and the claims it depends on.

    `claims` holds claim text rather than indices. An index into a list a model
    produced is one renumbering away from pointing at the wrong thing, and the
    text is what the reconcile stage keys on anyway.
    """

    text: str
    claims: list[str] = field(default_factory=list)


class DraftParser:
    """Validates the two calls the drafting stage makes.

    Stricter than the discovery parser in one way and looser in another. A
    statement with no claims is kept, because "we propose two training
    sessions" rests on nothing checkable and is a legitimate proposal. A claim
    naming a placeholder is dropped, because it would either leak or be
    refused downstream, and dropping it here makes the reason visible.
    """

    def __init__(self, base: ClaudeParser | None = None):
        self._base = base or ClaudeParser()

    def parse_draft(
        self,
        text: str,
        slot: Slot,
        max_claims: int,
    ) -> tuple[list[DraftedStatement], list[DraftedClaim]]:
        raw = self._base.parse_json(text)

        entries = raw.get("statements")
        if not isinstance(entries, list):
            raise ValueError("'statements' must be a list.")

        claim_entries = raw.get("claims")
        if not isinstance(claim_entries, list):
            raise ValueError("'claims' must be a list.")

        claims: list[DraftedClaim] = []
        seen_claims: set[str] = set()

        for entry in claim_entries:
            if not isinstance(entry, dict):
                continue

            claim_text = entry.get("claim")
            if not isinstance(claim_text, str) or not claim_text.strip():
                continue

            claim_text = claim_text.strip()
            if claim_text in seen_claims:
                continue

            if len(claims) >= max_claims:
                # Each claim costs a retrieval, a Claude call and possibly a
                # public search. The cap is what keeps this stage minutes
                # rather than tens of minutes.
                log.info("dropping a drafted claim over the research budget")
                continue

            query = entry.get("query")
            query = query.strip() if isinstance(query, str) and query.strip() else None

            # A query still carrying a placeholder would be refused by
            # external_gate anyway. Dropping the query rather than the claim
            # leaves it checkable internally and honestly unsettled after.
            if query and PLACEHOLDER.search(query):
                log.info("dropping a research query that still names an entity")
                query = None

            seen_claims.add(claim_text)
            claims.append(DraftedClaim(text=claim_text, query=query))

        known_claims = {claim.text for claim in claims}
        statements: list[DraftedStatement] = []

        for entry in entries:
            if not isinstance(entry, dict):
                continue

            statement = entry.get("statement")
            if not isinstance(statement, str) or not statement.strip():
                continue

            if len(statements) >= MAX_DRAFT_STATEMENTS:
                continue

            rests_on = entry.get("rests_on")
            rests_on = rests_on if isinstance(rests_on, list) else []

            statements.append(
                DraftedStatement(
                    text=statement.strip(),
                    # Only claims that were actually declared. A statement
                    # citing a claim nobody listed is a statement whose support
                    # cannot be checked, so the citation is dropped and the
                    # statement stands on its own.
                    claims=[
                        item.strip()
                        for item in rests_on
                        if isinstance(item, str) and item.strip() in known_claims
                    ],
                )
            )

        if not statements:
            raise ValueError("The draft contained no usable statements.")

        return statements, claims

    def parse_reconcile(
        self,
        text: str,
        claims: list[DraftedClaim],
    ) -> list[DraftedClaim]:
        """Attach a verdict to each claim that had evidence.

        A claim the response says nothing about stays unsettled. That is the
        safe direction: an unjudged claim is one nobody ruled on, and treating
        silence as support is how an unchecked assertion reaches a client.
        """
        raw = self._base.parse_json(text)

        entries = raw.get("verdicts")
        if not isinstance(entries, list):
            raise ValueError("'verdicts' must be a list.")

        by_text = {claim.text: claim for claim in claims}
        judged: dict[str, str] = {}

        for entry in entries:
            if not isinstance(entry, dict):
                continue

            claim_text = entry.get("claim")
            verdict = entry.get("verdict")

            if not isinstance(claim_text, str) or claim_text.strip() not in by_text:
                continue
            if verdict not in VERDICTS:
                continue

            judged[claim_text.strip()] = verdict

        return [
            replace(claim, verdict=judged.get(claim.text, "unsettled"))
            for claim in claims
        ]


# ---------------------------------------------------------------- the checks

RISK_SEVERITIES = frozenset({"high", "medium", "low"})


class RiskParser:
    """Validates the contradiction check.

    One rule carries it: a contradiction must name the two facts it is
    between, and both must exist. A finding that cannot point at both sides is
    not a contradiction, it is an opinion about the proposal, and the plan
    screen is not the place for one.
    """

    def __init__(self, base: ClaudeParser | None = None):
        self._base = base or ClaudeParser()

    def parse_contradictions(self, text: str, facts: list[Fact]):
        from proposal.checks import Risk

        raw = self._base.parse_json(text)

        entries = raw.get("contradictions")
        if not isinstance(entries, list):
            raise ValueError("'contradictions' must be a list.")

        known = {fact.fact_id: fact for fact in facts}
        risks = []
        dropped = 0

        for entry in entries:
            if not isinstance(entry, dict):
                dropped += 1
                continue

            summary = entry.get("summary")
            if not isinstance(summary, str) or not summary.strip():
                dropped += 1
                continue

            cited = entry.get("fact_ids")
            cited = cited if isinstance(cited, list) else []

            valid = [
                fact_id
                for fact_id in cited
                if isinstance(fact_id, str) and fact_id in known
            ]

            # Two sides, or it is not a contradiction.
            if len(set(valid)) < 2:
                dropped += 1
                continue

            severity = entry.get("severity")
            suggestion = entry.get("suggestion")

            risks.append(
                Risk(
                    kind="contradiction",
                    severity=severity if severity in RISK_SEVERITIES else "medium",
                    summary=summary.strip(),
                    suggestion=(
                        suggestion.strip()
                        if isinstance(suggestion, str) and suggestion.strip()
                        else "Decide which of the two is right and remove the other."
                    ),
                    slot_ids=sorted(
                        {known[fact_id].slot_id for fact_id in valid}
                    ),
                    fact_ids=list(dict.fromkeys(valid)),
                )
            )

        if dropped:
            log.info("dropped %d untraceable contradiction(s)", dropped)

        return risks


@dataclass(frozen=True)
class ParsedEdit:
    """What the model said an instruction refers to, once validated.

    Deliberately not an `Edit`. The parser establishes the kind and the target
    and checks both against the state; authorship, blast radius and the export
    gate are settled afterwards in code. Keeping them apart is what stops a
    model response from arriving pre-loaded with an origin.
    """

    kind: str  # "fact" | "prose" | "unclear"
    slot_id: str = ""
    value: str = ""
    section_id: str = ""
    note: str = ""
    reason: str = ""


class EditParser:
    """Validates one edit classification.

    Two rules, both the same rule the rest of this feature runs on: a claim
    about the proposal has to point at something in the proposal. A fact edit
    names a slot that exists. A prose edit names a section that was actually
    written. Anything else becomes "unclear", which is a real answer here
    rather than a failure: asking is cheaper than rewriting the wrong section.
    """

    def __init__(self, base: ClaudeParser | None = None):
        self._base = base or ClaudeParser()

    def parse(
        self,
        text: str,
        state: ProposalState,
        written: set[str],
    ) -> ParsedEdit:
        raw = self._base.parse_json(text)
        kind = raw.get("kind")

        if kind == "fact":
            slot_id = raw.get("slot_id")
            value = raw.get("value")
            known = {slot.slot_id for slot in state.slots}

            if not isinstance(slot_id, str) or slot_id not in known:
                return ParsedEdit(
                    "unclear", reason="Which part of the proposal should change?"
                )
            if not isinstance(value, str) or not value.strip():
                return ParsedEdit(
                    "unclear", reason="What should it say instead?"
                )

            return ParsedEdit("fact", slot_id=slot_id, value=value.strip())

        if kind == "prose":
            section_id = raw.get("section_id")

            if not isinstance(section_id, str) or section_id not in written:
                return ParsedEdit(
                    "unclear", reason="Which section did you mean?"
                )

            note = raw.get("note")

            return ParsedEdit(
                "prose",
                section_id=section_id,
                note=note.strip() if isinstance(note, str) and note.strip() else "",
            )

        reason = raw.get("reason")

        return ParsedEdit(
            "unclear",
            reason=reason.strip()
            if isinstance(reason, str) and reason.strip()
            else "Say which part to change, and what it should say.",
        )
