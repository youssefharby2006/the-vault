"""Changing a proposal after it has been written.

An edit instruction is one sentence, and the whole difficulty is that two
sentences that look alike have completely different blast radii:

    "make it 16 weeks"              changes a fact. The timeline section, the
                                    approach and the pricing all read the
                                    timeline, so all three are now wrong.
    "make the summary shorter"      changes one section's prose. No fact moves
                                    and nothing else is affected.

So the interpreter's job is not to perform the edit. It is to say which of the
two this is, and for the first kind, which sections stop being true. The person
sees "3 sections will be rewritten" and agrees to it before anything is
rewritten, because on this hardware that sentence is minutes of their time.

**A ledger edit re-authors a fact, so authorship is checked.** The new value is
written by a model reading the instruction, and a model that rounds "about four
months" to "16 weeks" has invented a commitment. The rule: every figure in the
new value has to appear in what the person typed. If it does, the value is
theirs and lands as `from_user`. If it does not, it lands as `model_assumed`
and blocks the export until they read it. That is the same gate everything else
passes through, applied at the one point where a value changes hands.

**Ambiguity is an outcome, not a guess.** An instruction naming neither a fact
nor a section comes back unclear, with the question to ask. Rewriting the wrong
section is more expensive than asking.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from claude.interface import ClaudeClient
from claude.model import ClaudeRequest
from config import CLAUDE_TIMEOUT_SECONDS
from proposal.generate import unsupported_figures
from proposal.ledger import make_fact
from proposal.model import ProposalState
from proposal.parser import EditParser, ParsedEdit
from proposal.prompts import build_edit_prompt
from proposal.sections import stale_for
from timing import elapsed_ms, log_timing

log = logging.getLogger(__name__)

PARSE_ATTEMPTS = 2


@dataclass(frozen=True)
class LedgerEdit:
    """A value changes, and everything that reads it goes stale."""

    slot_id: str
    value: str
    # from_user when every figure in the value came from the instruction,
    # model_assumed when the model supplied one of its own.
    origin: str
    # Written sections that stop being true. What the person agrees to before
    # anything is rewritten.
    stale: tuple[str, ...]
    # Figures the model introduced that the instruction does not contain. The
    # reason `origin` is what it is, shown rather than merely acted on.
    invented: tuple[str, ...] = ()

    @property
    def needs_confirmation(self) -> bool:
        return self.origin == "model_assumed"


@dataclass(frozen=True)
class ProseEdit:
    """One section is rewritten. No fact moves, nothing else is affected."""

    section_id: str
    note: str


@dataclass(frozen=True)
class UnclearEdit:
    """The instruction did not name anything this can act on."""

    reason: str


Edit = LedgerEdit | ProseEdit | UnclearEdit


class EditInterpreter:
    """One Claude call that classifies an instruction. The code decides the
    rest.

    The model never sets the origin, never picks which sections are stale and
    never chooses whether a change is allowed. It reads one sentence against
    the ledger and the section list and says which thing is being talked
    about, which is the part that needs language and not the part that needs
    judgement.
    """

    def __init__(self, client: ClaudeClient, parser: EditParser | None = None):
        self._client = client
        self._parser = parser or EditParser()

    async def interpret(
        self,
        state: ProposalState,
        instruction: str,
        written: set[str],
    ) -> Edit:
        """Read one instruction. Runs on the sanitized ledger; caller restores.

        `written` is the sections that exist, so a prose edit cannot name one
        that was never generated and a stale list cannot promise to rewrite
        something that does not exist yet.
        """
        text = instruction.strip()

        if not text:
            return UnclearEdit("Say what you would like changed.")

        started = time.perf_counter()

        request = ClaudeRequest(
            build_edit_prompt(text, state, written),
            "proposal_edit",
            CLAUDE_TIMEOUT_SECONDS,
        )

        for attempt in range(PARSE_ATTEMPTS):
            response = await self._client.run(request)

            if not response.success:
                raise RuntimeError(response.error or "Claude edit call failed.")

            try:
                parsed = self._parser.parse(response.text, state, written)
                break
            except ValueError:
                if attempt == PARSE_ATTEMPTS - 1:
                    raise
        else:  # pragma: no cover - the loop always breaks or raises
            raise RuntimeError("Edit retry loop exited unexpectedly.")

        edit = self._settle(parsed, text, written)

        log_timing(
            "stage",
            stage="edit",
            total_ms=elapsed_ms(started),
            kind=type(edit).__name__,
            stale=len(edit.stale) if isinstance(edit, LedgerEdit) else 0,
            status="ok",
        )

        return edit

    def _settle(
        self,
        parsed: ParsedEdit,
        instruction: str,
        written: set[str],
    ) -> Edit:
        """Everything the model was not allowed to decide.

        The parser has established what kind of edit this is and which slot or
        section it names, both checked against the state. Authorship, blast
        radius and the export gate are settled here, in code.
        """
        if parsed.kind == "prose":
            return ProseEdit(section_id=parsed.section_id, note=parsed.note)

        if parsed.kind != "fact":
            return UnclearEdit(parsed.reason or "Say which part to change.")

        # Authorship. A figure the person did not type is the model's, and the
        # model's values are gated until somebody reads them.
        invented = unsupported_figures(parsed.value, instruction)

        return LedgerEdit(
            slot_id=parsed.slot_id,
            value=parsed.value,
            origin="model_assumed" if invented else "from_user",
            # Only sections that exist. Promising to rewrite one that was never
            # generated is a promise the next step cannot keep.
            stale=tuple(
                section_id
                for section_id in sorted(stale_for({parsed.slot_id}))
                if section_id in written
            ),
            invented=tuple(invented),
        )


def apply_ledger_edit(state: ProposalState, edit: LedgerEdit) -> ProposalState:
    """The new ledger, with the old value gone rather than sitting beside it.

    Replacement is by slot, not by fact id. A slot holding both "eight weeks"
    and "sixteen weeks" is a proposal that contradicts itself, and the
    generator would be handed both. It is also the only definition that
    survives sanitization: fact ids are derived from values, and the values the
    interpreter saw were placeholders.
    """
    from dataclasses import replace

    kept = [fact for fact in state.facts if fact.slot_id != edit.slot_id]
    kept.append(make_fact(edit.slot_id, edit.value, edit.origin))

    return replace(state, facts=kept)
