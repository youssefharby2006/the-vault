"""What a proposal is made of, and what each part depends on.

The `depends_on` column does three jobs, which is why proposal types are not
needed in v1:

    inclusion   a section whose slots are empty is omitted. That is how
                "not every proposal needs every section" is answered without a
                category chosen up front.
    order       sections generate in dependency order, so the Executive
                Summary is written last and reads finished sections rather
                than raw facts.
    staleness   changing the timeline marks the sections that read it, and
                only those, for regeneration.

`shape` and `budget` do the other job. A proposal that is a wall of prose is
not a usable draft, and a model asked for "the Deliverables section" writes
three paragraphs where a table belongs. Shapes force a table where a table is
right and a list where a list is right, budgets keep sections short enough to
be read, and both happen to bound generation time, which on this hardware is
the difference between a draft and a coffee break.

One section from the original sketch is absent. Roles and Responsibilities has
no slot feeding it, and the rule here is that a section exists when its facts
do. Adding it means adding a `roles` slot to the catalogue first, which is a
decision about what the wizard asks rather than about what it writes.
"""

from __future__ import annotations

from dataclasses import dataclass

Shape = str  # "prose" | "bullets" | "table"


@dataclass(frozen=True)
class SectionSpec:
    """One section of the document, and the rules for producing it."""

    section_id: str
    number: int
    title: str
    # Slots this section reads. Changing any of them makes it stale.
    depends_on: tuple[str, ...]
    # Slots that must have a value for the section to appear at all. Empty
    # means the section is always included.
    requires: tuple[str, ...]
    shape: Shape
    # Written for the prompt, in the terms a writer would understand.
    budget: str
    # What the table's columns are. Table sections only.
    columns: tuple[str, ...] = ()
    # Sections that read the whole document rather than a slot. Always
    # included, always stale, always generated last.
    reads_everything: bool = False


SECTIONS: tuple[SectionSpec, ...] = (
    SectionSpec(
        section_id="executive_summary",
        number=1,
        title="Executive Summary",
        depends_on=(),
        requires=(),
        shape="prose",
        budget="120 to 180 words, two or three paragraphs",
        reads_everything=True,
    ),
    SectionSpec(
        section_id="understanding",
        number=2,
        title="Understanding of the Client",
        depends_on=("client", "current_situation", "objective"),
        requires=("current_situation",),
        shape="prose",
        budget="100 to 150 words, one or two paragraphs",
    ),
    SectionSpec(
        section_id="objectives",
        number=3,
        title="Objectives",
        depends_on=("objective", "success_criteria"),
        requires=("objective",),
        shape="bullets",
        budget="three to six bullets, one line each",
    ),
    SectionSpec(
        section_id="proposed_solution",
        number=4,
        title="Proposed Solution",
        depends_on=("proposed_solution", "scope"),
        requires=("proposed_solution",),
        shape="prose",
        budget="150 to 250 words, then up to five bullets if a list helps",
    ),
    SectionSpec(
        section_id="scope_of_work",
        number=5,
        title="Scope of Work",
        depends_on=("scope", "exclusions"),
        requires=("scope",),
        shape="bullets",
        budget="five to twelve bullets, grouped under short headings if useful",
    ),
    SectionSpec(
        section_id="deliverables",
        number=6,
        title="Deliverables",
        depends_on=("deliverables",),
        requires=("deliverables",),
        shape="table",
        budget="three to ten rows",
        columns=("Deliverable", "Description", "Format"),
    ),
    SectionSpec(
        section_id="approach",
        number=7,
        title="Project Approach",
        depends_on=("proposed_solution", "timeline", "scope"),
        requires=("proposed_solution",),
        shape="bullets",
        budget="three to six phases, one line each",
    ),
    SectionSpec(
        section_id="timeline",
        number=8,
        title="Timeline",
        depends_on=("timeline", "scope", "deliverables"),
        requires=("timeline",),
        shape="table",
        budget="three to eight rows",
        columns=("Phase", "Duration", "Milestone"),
    ),
    SectionSpec(
        section_id="assumptions",
        number=9,
        title="Assumptions",
        depends_on=("assumptions",),
        requires=("assumptions",),
        shape="bullets",
        budget="three to eight bullets",
    ),
    SectionSpec(
        section_id="out_of_scope",
        number=10,
        title="Out of Scope",
        depends_on=("exclusions",),
        requires=("exclusions",),
        shape="bullets",
        budget="three to eight bullets",
    ),
    SectionSpec(
        section_id="pricing",
        number=11,
        title="Pricing",
        depends_on=("pricing", "scope", "timeline"),
        requires=("pricing",),
        shape="table",
        budget="two to six rows",
        columns=("Item", "Basis", "Amount"),
    ),
    SectionSpec(
        section_id="next_steps",
        number=12,
        title="Next Steps",
        depends_on=(),
        requires=(),
        shape="bullets",
        budget="three to five bullets",
        reads_everything=True,
    ),
)

BY_ID = {spec.section_id: spec for spec in SECTIONS}


def included(answered_slot_ids: set[str]) -> list[SectionSpec]:
    """The sections this proposal gets, in the order they appear.

    A section whose required slots are all empty is omitted. That is the whole
    of "not every proposal needs every section": no types, no rules table, just
    the facts that exist.
    """
    return [
        spec
        for spec in SECTIONS
        if not spec.requires
        or any(slot_id in answered_slot_ids for slot_id in spec.requires)
    ]


def generation_order(specs: list[SectionSpec]) -> list[SectionSpec]:
    """The order to generate in, which is not the order they are read in.

    Sections that read the whole document go last, so the Executive Summary is
    written against finished sections rather than against raw facts. Everything
    else keeps document order, which is already dependency order: nothing here
    depends on a section printed after it.
    """
    return [
        *[spec for spec in specs if not spec.reads_everything],
        *[spec for spec in specs if spec.reads_everything],
    ]


def stale_for(changed_slot_ids: set[str]) -> set[str]:
    """Which sections a change to these slots invalidates.

    The point of the whole dependency map. Changing the timeline regenerates
    the three sections that read it plus the summary, not the twelve that
    exist. On this hardware that is the difference between an edit and a wait.
    """
    if not changed_slot_ids:
        return set()

    return {
        spec.section_id
        for spec in SECTIONS
        # A section that reads everything is stale whenever anything moves.
        if spec.reads_everything
        or changed_slot_ids.intersection(spec.depends_on)
    }
