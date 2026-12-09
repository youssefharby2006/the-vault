"""Turning a written proposal into a file someone can edit.

The last step, and the one place a commitment nobody read could leave the
building. So the gate is here, not in the browser: `blocked_reason` is checked
before a single byte is rendered, and it refuses on exactly the condition the
fact ledger exists to track.

    Anything a model supplied, that no person has confirmed, blocks the export.

Nothing here calls a model or reaches the network. The state and the sections
arrive already restored to real names, and they stay that way: this is the one
stage where confidential values are supposed to be in the output, because the
output goes to the consultant and then to their client. That also means there
is no sanitization to get wrong. See ADR-002 on where substitution happens.

**Format sits behind an interface** (NFR-4). `ProposalExporter` names what a
format has to do, and `DocxExporter` is the one implementation v1 ships. A
second format is a second class, not a branch in this one.

**What this deliberately does not produce.** No branding, no cover artwork, no
PDF. v1's output is an editable draft: correct structure, real Word headings so
the navigation pane works, real tables so columns can be dragged. Making it
look like the finished article is the consultant's job, and the point at which
their judgement gets applied.
"""

from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from docx import Document
from docx.shared import Pt

from proposal.ledger import for_slot, unconfirmed_assumptions
from proposal.model import ProposalState
from timing import timed

log = logging.getLogger(__name__)

# How a fact's origin reads to a person, in the annotated appendix.
ORIGIN_LABEL = {
    "from_document": "read from the brief",
    "from_user": "you said",
    "from_vault": "from the Vault",
    "model_assumed": "drafted by Vault",
}


@dataclass(frozen=True)
class ExportSection:
    """One written section, as the exporter needs it.

    A narrowing of `generate.Section`: the exporter has no use for a status or
    an error, because a failed section is dropped before it gets here. Declared
    separately rather than imported so the file format does not depend on the
    shape of the generator's output.
    """

    number: int
    title: str
    shape: str
    body: str
    # Figures the traceability check could not match to the ledger. Shown in
    # the annotated copy only: a client-facing draft with the model's doubts
    # printed in it is not a draft anybody can send.
    untraceable: tuple[str, ...] = ()


class ProposalExporter(Protocol):
    """What a format has to be able to do.

    Two attributes and one method. `render` returns bytes rather than writing a
    file, because whether this becomes a download, an attachment or a path on
    disk is the caller's business and not the format's.
    """

    extension: str
    media_type: str

    def render(
        self,
        state: ProposalState,
        sections: list[ExportSection],
        *,
        annotated: bool = False,
    ) -> bytes: ...


def blocked_reason(state: ProposalState) -> str | None:
    """Why this proposal cannot be exported, or None when it can.

    The export gate in one function, phrased for the person who has to act on
    it. It names the count and the items rather than saying "not ready", which
    would leave someone hunting through eleven checklist rows for the two that
    matter.
    """
    unconfirmed = unconfirmed_assumptions(state)
    if not unconfirmed:
        return None

    labels = {slot.slot_id: slot.label for slot in state.slots}
    named = sorted({labels.get(fact.slot_id, fact.slot_id) for fact in unconfirmed})

    one = len(unconfirmed) == 1
    return (
        f"{len(unconfirmed)} {'value' if one else 'values'} Vault drafted "
        f"{'has' if one else 'have'} not been read yet: {', '.join(named)}. "
        f"Confirm {'it' if one else 'them'} and this can be exported."
    )


def filename_for(state: ProposalState, extension: str) -> str:
    """A filename a person can find again in a downloads folder.

    The client and the date, because that is how a consultant with four
    proposals thinks about which is which. Reduced to characters every
    filesystem accepts, and never empty.
    """
    client = for_slot(state.facts, "client")
    stem = _slug(client[0].value) if client else ""
    return f"{stem or 'proposal'}-proposal-{date.today().isoformat()}.{extension}"


class DocxExporter:
    """Word, through python-docx, already a dependency because uploads are
    parsed with it.

    Built on Word's own styles rather than hand-set fonts. `Heading 1` is what
    makes the navigation pane work and what lets a consultant restyle the whole
    document from the theme; a bold 16pt run that looks identical does neither.
    """

    extension = "docx"
    media_type = (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )

    def render(
        self,
        state: ProposalState,
        sections: list[ExportSection],
        *,
        annotated: bool = False,
    ) -> bytes:
        with timed(
            "proposal",
            stage="export",
            fmt=self.extension,
            sections=len(sections),
            annotated=annotated,
        ):
            document = Document()
            self._title(document, state, annotated=annotated)

            for section in sorted(sections, key=lambda item: item.number):
                self._section(document, section, annotated=annotated)

            if annotated:
                self._provenance(document, state)

            buffer = io.BytesIO()
            document.save(buffer)
            return buffer.getvalue()

    # ---------------------------------------------------------------- pieces

    def _title(self, document, state: ProposalState, *, annotated: bool) -> None:
        client = for_slot(state.facts, "client")
        name = client[0].value.strip() if client else ""

        document.add_heading(f"Proposal for {name}" if name else "Proposal", level=0)

        subtitle = document.add_paragraph(date.today().strftime("%d %B %Y"))
        subtitle.runs[0].font.size = Pt(10)

        if annotated:
            # Said at the top, where it cannot be missed. The whole risk of an
            # annotated copy is that it reaches a client looking like the real
            # one.
            note = document.add_paragraph(
                "Internal copy. Shows where every value came from. Not for sending."
            )
            note.runs[0].italic = True

    def _section(self, document, section: ExportSection, *, annotated: bool) -> None:
        document.add_heading(section.title, level=1)

        if section.shape == "table":
            self._table(document, section.body)
        elif section.shape == "bullets":
            self._bullets(document, section.body)
        else:
            self._prose(document, section.body)

        if annotated and section.untraceable:
            flag = document.add_paragraph(
                "Not traceable to any answer: " + ", ".join(section.untraceable)
            )
            flag.runs[0].italic = True

    def _prose(self, document, body: str) -> None:
        for block in re.split(r"\n{2,}", body.strip()):
            text = block.strip()
            if text:
                document.add_paragraph(text)

    def _bullets(self, document, body: str) -> None:
        items = [
            line.strip()[2:].strip()
            for line in body.splitlines()
            if line.strip().startswith("- ")
        ]

        if not items:
            # A bullets section that came back as prose. The mismatch is
            # already reported upstream; losing the text over it would not be.
            self._prose(document, body)
            return

        for item in items:
            document.add_paragraph(item, style="List Bullet")

    def _table(self, document, body: str) -> None:
        rows = _markdown_rows(body)

        if not rows:
            self._prose(document, body)
            return

        header, *rest = rows
        table = document.add_table(rows=1, cols=len(header))
        table.style = "Table Grid"
        _fill(table.rows[0].cells, header, bold=True)

        for row in rest:
            # A short row leaves the remaining cells empty rather than dropping
            # the row. A half-filled row is visible and fixable in Word; a
            # missing one is neither.
            _fill(table.add_row().cells, row)

    def _provenance(self, document, state: ProposalState) -> None:
        """The appendix that makes this copy internal.

        Every value, where it came from, and whether a person has read it. This
        is what a reviewer checks a proposal against, and the reason
        `annotated` exists at all.
        """
        document.add_page_break()
        document.add_heading("Where each value came from", level=1)

        labels = {slot.slot_id: slot.label for slot in state.slots}
        table = document.add_table(rows=1, cols=4)
        table.style = "Table Grid"
        _fill(table.rows[0].cells, ("Item", "Value", "Source", "Read"), bold=True)

        for fact in state.facts:
            source = ORIGIN_LABEL.get(fact.origin, fact.origin)
            if fact.evidence:
                source += f" ({fact.evidence})"

            _fill(
                table.add_row().cells,
                (
                    labels.get(fact.slot_id, fact.slot_id),
                    fact.value,
                    source,
                    "no" if fact.needs_confirmation else "yes",
                ),
            )


def _fill(cells, values, *, bold: bool = False) -> None:
    for cell, text in zip(cells, values):
        cell.text = text
        if not bold:
            continue
        for paragraph in cell.paragraphs:
            for run in paragraph.runs:
                run.bold = True


def _markdown_rows(body: str) -> list[list[str]]:
    """Pipe rows to cells, with the separator row dropped as scaffolding."""
    rows: list[list[str]] = []

    for line in body.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        if re.fullmatch(r"\|[\s|:-]+\|", stripped):
            continue
        rows.append([cell.strip() for cell in stripped.strip("|").split("|")])

    return rows


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:60]
