"""Writing the proposal, one section at a time.

One model call per section, not one per document. That is the architecture
rather than an optimisation, and it holds for four reasons that have nothing to
do with speed:

    the edit loop needs sections it can address one at a time
    a failure should cost a section, not the whole draft
    progress has to be visible while a person waits
    a section whose facts are absent has to be omittable

Speed is the fifth reason, and on a machine where local generation runs at a
few tokens a second it is not a small one.

Two properties this module is responsible for.

**Nothing it writes is untraceable.** Every figure in a generated section is
checked back against the ledger afterwards, and anything that appears in the
prose but nowhere in the facts is reported. It is not deleted: a flagged
section with a visible flag is more useful than a silently edited one, and the
consultant is the one who decides whether the model rounded a number or
invented it. This is the generation-side half of the rule the fact ledger
exists for.

**A section that fails costs itself.** One bad response leaves eleven good
sections standing, exactly as one unreadable document does not end a review.

Sanitization is unchanged: the ledger goes out in placeholders and real names
come back at the API boundary, once, after every call is done.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

from generation.service import GenerationService
from LLM.model import Message
from proposal.ledger import for_slot
from proposal.model import ProposalState
from proposal.prompts import build_section_prompt
from proposal.sections import SectionSpec, generation_order, included
from timing import elapsed_ms, timed

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Section:
    """One written section, and what is wrong with it."""

    section_id: str
    number: int
    title: str
    shape: str
    body: str
    # Figures in the prose that appear nowhere in the ledger. Reported, not
    # removed: the consultant decides whether the model rounded or invented.
    untraceable: list[str] = field(default_factory=list)
    # True when a bullets section came back as prose, or a table came back
    # without a table. Cosmetic, and worth knowing before export.
    shape_mismatch: bool = False
    status: str = "ok"
    error: str | None = None


class SectionGenerator:
    """Writes sections. Knows nothing about transport or restoration.

    `generation_service` is built on PROPOSAL_GENERATION_BACKEND, which is
    independent of the reviewer's setting: a review arranges findings that
    already exist, a proposal writes a dozen sections from nothing, and the
    likely end state is one local and one through Claude.
    """

    def __init__(self, generation_service: GenerationService):
        self._generation = generation_service

    def plan(self, state: ProposalState) -> list[SectionSpec]:
        """Which sections this proposal gets, in the order to write them."""
        answered = {
            slot.slot_id
            for slot in state.slots
            if for_slot(state.facts, slot.slot_id)
        }
        return generation_order(included(answered))

    def stream_section(
        self,
        state: ProposalState,
        spec: SectionSpec,
        written: list[tuple[str, str]] | None = None,
        note: str = "",
    ) -> Iterator[str]:
        """Yield the section as it is written.

        A generator rather than a return value because this is the one stage a
        person watches happen. On the local backend a section is tens of
        seconds; a spinner for that long tells the reader nothing except that
        the tab has not crashed.
        """
        prompt = build_section_prompt(spec, state, written, note)
        messages = [Message(role="user", content=prompt)]

        yield from self._generation.stream_messages(messages)

    def write(
        self,
        state: ProposalState,
        spec: SectionSpec,
        written: list[tuple[str, str]] | None = None,
        on_token=None,
        note: str = "",
    ) -> Section:
        """Write one section, checking it before returning it.

        `note` carries a rewrite instruction from the edit loop. The checks
        below run on the result either way: a section rewritten to read better
        is checked against the ledger exactly as a first draft is.
        """
        started = time.perf_counter()
        pieces: list[str] = []
        first = True

        with timed(
            "section",
            section_id=spec.section_id,
            shape=spec.shape,
        ) as line:
            try:
                for piece in self.stream_section(state, spec, written, note):
                    if first:
                        first = False
                        line["ttft_ms"] = elapsed_ms(started)

                    pieces.append(piece)
                    if on_token is not None:
                        on_token(piece)
            except Exception as error:
                # One bad response leaves the other sections standing.
                log.error(
                    "section %s failed (%s)",
                    spec.section_id,
                    type(error).__name__,
                )
                line["status_detail"] = "failed"

                return Section(
                    section_id=spec.section_id,
                    number=spec.number,
                    title=spec.title,
                    shape=spec.shape,
                    body="",
                    status="failed",
                    error=type(error).__name__,
                )

            body = _clean(spec, "".join(pieces))
            untraceable = untraceable_figures(body, state)

            line["chars"] = len(body)
            line["untraceable"] = len(untraceable)

        return Section(
            section_id=spec.section_id,
            number=spec.number,
            title=spec.title,
            shape=spec.shape,
            body=body,
            untraceable=untraceable,
            shape_mismatch=_shape_mismatch(spec, body),
        )


# ------------------------------------------------------------- traceability

# What counts as a figure worth checking. Deliberately not "any number": a
# phase numbered 2 and a heading numbered 4 are structure, not commitments,
# and flagging them would bury the one that matters.
#
#   money            a currency symbol or a comma-grouped or decimal number
#   quantity         a number followed by a unit a client could hold us to
#   dates            a month name, with or without a year
_MONEY = re.compile(r"[$£€]\s?\d[\d,.]*|\b\d{1,3}(?:,\d{3})+(?:\.\d+)?\b|\b\d+\.\d+\b")

_UNITS = (
    "week", "weeks", "day", "days", "month", "months", "year", "years",
    "hour", "hours", "sprint", "sprints", "user", "users", "seat", "seats",
    "licence", "licences", "license", "licenses", "pipeline", "pipelines",
    "record", "records", "session", "sessions", "workshop", "workshops",
    "integration", "integrations", "environment", "environments", "%",
)

_QUANTITY = re.compile(
    r"\b\d[\d,.]*\s*(?:" + "|".join(re.escape(unit) for unit in _UNITS) + r")\b",
    re.IGNORECASE,
)

_MONTHS = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|"
    r"October|November|December|Q[1-4])\b(?:\s+\d{4})?",
    re.IGNORECASE,
)

# Markdown scaffolding, so a table separator row and a bullet marker are not
# read as content.
_SCAFFOLD = re.compile(r"^[\s|:\-]+$", re.MULTILINE)


def figures_in(text: str) -> list[str]:
    """Every money amount, quantity and date in a piece of text, in order.

    Scaffolding is removed first: a numbered phase and a table separator are
    structure, not commitments, and flagging them would bury the one that
    matters.
    """
    stripped = _SCAFFOLD.sub("", text)

    found: list[str] = []
    for pattern in (_MONEY, _QUANTITY, _MONTHS):
        found.extend(match.group(0).strip() for match in pattern.finditer(stripped))

    return list(dict.fromkeys(found))


def unsupported_figures(text: str, source: str) -> list[str]:
    """Figures in `text` that do not appear in `source`.

    Comparison is on digits and letters only, so "40,000" matches "40000" and a
    trailing full stop does not create a false alarm.

    Two callers with the same question and different sources: generation asks
    it of a written section against the ledger, and the edit loop asks it of a
    rewritten value against what the person actually typed.
    """
    figures = figures_in(text)
    if not figures:
        return []

    corpus = _normalise(source)

    return [
        figure
        for figure in figures
        if _normalise(figure) and _normalise(figure) not in corpus
    ]


def untraceable_figures(body: str, state: ProposalState) -> list[str]:
    """Figures in the prose that appear nowhere in the ledger.

    Checked against the whole ledger rather than against this section's own
    slots. A number a person put anywhere in this proposal is a number a person
    put there; the thing worth catching is the one nobody did.
    """
    return unsupported_figures(body, " ".join(fact.value for fact in state.facts))


# Durations and counts in a proposal are written either way: a fact says
# "Eight weeks" and the prose says "8 weeks", and flagging that as invented
# would bury the figure that actually is. Deliberately stops at twelve.
# Compound words ("forty thousand") are not handled, and do not need to be:
# money is written in digits.
_NUMBER_WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
    "eleven": "11", "twelve": "12",
}


_TOKEN = re.compile("[a-z0-9%]+")


def _normalise(text: str) -> str:
    """Compare on content rather than on formatting.

    Tokenised rather than pattern-substituted, so a number word is only
    replaced when it is a whole token: "none" must not become "n1".
    """
    return "".join(
        _NUMBER_WORDS.get(token, token)
        for token in _TOKEN.findall(text.lower())
    )


# ------------------------------------------------------------------ cleaning


def _clean(spec: SectionSpec, text: str) -> str:
    """Strip what the model was told not to add but sometimes does.

    A heading for the section it was asked to write is the common one: the
    document supplies its own, and a second copy inside the body renders as a
    duplicate in Word.
    """
    body = text.strip()

    # A leading markdown heading, or the section title on its own first line.
    lines = body.splitlines()
    while lines:
        head = lines[0].strip()
        if not head:
            lines.pop(0)
            continue
        stripped = head.lstrip("#").strip().rstrip(":").lower()
        if stripped == spec.title.lower() or stripped == f"{spec.number}. {spec.title}".lower():
            lines.pop(0)
            continue
        break

    return "\n".join(lines).strip()


def _shape_mismatch(spec: SectionSpec, body: str) -> bool:
    """Whether the section came back in the wrong form.

    Cosmetic rather than fatal, and worth knowing before a table renders as a
    paragraph in a client's Word document.
    """
    if not body:
        return False

    if spec.shape == "bullets":
        return not any(line.strip().startswith("- ") for line in body.splitlines())

    if spec.shape == "table":
        return "|" not in body

    if spec.shape == "prose":
        return body.lstrip().startswith("- ")

    return False
