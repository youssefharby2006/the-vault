"""Compare detectors on one document: recall and speed together.

Speed alone is meaningless here. This is the zero-leak gate, so a detector that
is ten times faster and misses one name is worse than useless. Every name in the
document below is planted and known, so recall is measured rather than eyeballed,
and the public technology names are checked too: a sanitized document that says
[[BRAND_4]] where it said HubSpot has lost the word the research needs.

**The document is deliberately long.** An earlier version of this file used a
700-character sample, which fits in one window and therefore measured the wrong
thing. Real documents in this project run 17,000 to 21,600 characters and take
the generative detector three to eleven minutes, because the cost is per window
and the output is a JSON list whose length grows with the number of names found.
A benchmark that never crosses a window boundary cannot see that.

**What a pass means.** Zero planted names surviving, and zero public names lost.
Not "close". Recall is reported per name so a near miss is legible rather than a
single red word.

Usage:

    python bench/detector_recall.py                     # the pulled Ollama models
    python bench/detector_recall.py qwen3:8b qwen3:4b   # named models
    python bench/detector_recall.py ner                 # the encoder detector
    python bench/detector_recall.py all                 # everything available
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

# The client default is 120s, and one window of this document takes longer than
# that on a CPU. Deployment sets 1000 (see DOCKER.md); the bench has to as well,
# or it measures a timeout rather than a detector.
os.environ.setdefault("OLLAMA_REQUEST_TIMEOUT_SECONDS", "1000")

from LLM.ollama_server import OllamaServer  # noqa: E402
from sanitize.service import SanitizationService  # noqa: E402

# Planted names, and what must survive. Mixed shapes on purpose: companies with
# and without suffixes, people with non-Anglo names, project codenames that are
# ordinary words, and public technology that must NOT be touched.
CLIENTS = [
    "Northwind Traders LLC",
    "Contoso Holdings",
    "Fabrikam",
    "Adventure Works Group",
    "Litware Retail",
]
PEOPLE = [
    "Sara Malik",
    "Youssef Haddad",
    "Dana Whitfield",
    "Priya Raghunathan",
    "Tomas Lindqvist",
]
PROJECTS = ["Project Atlas", "Bluebird", "Northstar", "Project Meridian"]
PARTNERS = ["Tailspin Consulting", "Wingtip Partners"]

PUBLIC = [
    "HubSpot",
    "Salesforce",
    "Google Ads",
    "AWS",
    "Slack",
    "Zapier",
    "Marketo",
    "Zendesk",
]

SECRETS = CLIENTS + PEOPLE + PROJECTS + PARTNERS


def _section(number: int, title: str, body: str) -> str:
    return f"\n\n{number}. {title}\n{'-' * (len(title) + 3)}\n{body.strip()}\n"


# Filler that reads like the corpus rather than lorem ipsum. A detector's job is
# to pick names out of consultancy prose, and prose is what changes how hard
# that is.
FILLER = """
The engagement follows the standard delivery model. Discovery runs first and
establishes the current state of the portal, the objects in use, the properties
that carry meaning, and the automations that already exist. Findings are written
up and reviewed before any configuration work begins, because a rebuild that
starts from an assumption about the data model is a rebuild that gets done
twice. Reporting requirements are gathered in the same pass, since a dashboard
that has to be retrofitted usually means a property that should have existed
from the start.

Configuration follows discovery. Pipelines and stages are agreed in writing
before they are built, and every automation is documented with its entry
criteria, its actions and its suppression rules. Enrolment settings are recorded
explicitly, because re-enrolment behaviour is the single most common source of
surprise after go-live. Data migration is staged: a sample first, checked
against the source, then the full load once the mapping is signed off.

Training and handover close the engagement. Sessions are recorded and the
recordings are kept in the shared workspace. A runbook is produced covering the
day-to-day operations the team will own, the escalation path for anything
outside it, and the review cadence for the first quarter after go-live.
"""


def _build_document() -> str:
    parts = [
        "STATEMENT OF WORK AND PROJECT PROPOSAL",
        "Confidential. Prepared for internal review.",
    ]

    parts.append(
        _section(
            1,
            "Parties and Scope",
            f"""
{CLIENTS[0]} ("the Client") engaged {PARTNERS[0]} ("the Consultancy") to deliver
{PROJECTS[0]}, a consolidation of two HubSpot portals following the acquisition
of {CLIENTS[2]}. {PEOPLE[0]} is the account owner on the Client side and
{PEOPLE[1]} signs off technical acceptance. Day-to-day delivery is coordinated
by {PEOPLE[2]} of {PARTNERS[0]}.

{FILLER}
""",
        )
    )

    parts.append(
        _section(
            2,
            "Current Situation",
            f"""
{CLIENTS[0]} operates two production portals. The first was configured in 2019
and carries the majority of the deal history. The second came in with
{CLIENTS[2]} and duplicates several custom objects. Reporting is currently
assembled by hand in Excel because neither portal holds the whole picture.
Contacts sync to Salesforce nightly through Zapier, and paid media attribution
comes from Google Ads. Support conversations sit in Zendesk and are not linked
to deals at all.

{FILLER}
""",
        )
    )

    parts.append(
        _section(
            3,
            "Proposed Solution",
            f"""
The Consultancy proposes a single consolidated portal. {PROJECTS[1]} is the
internal name for the migration workstream and {PROJECTS[2]} for the reporting
rebuild that follows it. {PEOPLE[3]} leads the data mapping and
{PEOPLE[4]} owns the automation rebuild. {PARTNERS[1]} is subcontracted for the
Marketo decommissioning only and has no access to the production portal.

{FILLER}
""",
        )
    )

    parts.append(
        _section(
            4,
            "Assumptions",
            f"""
{CLIENTS[1]} provides API credentials before kickoff and remains the contracting
entity for invoicing. {CLIENTS[3]} is out of scope for this phase and its portal
is untouched. {CLIENTS[4]} data is excluded entirely pending the outcome of the
separate {PROJECTS[3]} review. Infrastructure remains on AWS and notifications
continue to route through Slack.

{FILLER}
""",
        )
    )

    parts.append(
        _section(
            5,
            "Commercials and Contacts",
            f"""
Fees are fixed for the consolidation and time-and-materials for anything arising
from the {PROJECTS[3]} review. Invoices go to {CLIENTS[1]} and are approved by
{PEOPLE[2]}. Technical escalation is to {PEOPLE[1]} in the first instance and
then to {PEOPLE[0]}.

Contact: sara.malik@northwind-traders.ae, portal 4419, +971 4 555 0182.

{FILLER}
""",
        )
    )

    parts.append(
        _section(
            6,
            "Timeline and Milestones",
            f"""
Kickoff is scheduled for the first Monday after signature. {PEOPLE[3]} runs the
data mapping workshop in week two, attended by {PEOPLE[0]} and the reporting
lead from {CLIENTS[0]}. The {PROJECTS[1]} cutover is provisionally set for week
six and requires a freeze on the {CLIENTS[2]} portal for forty-eight hours.
{PROJECTS[2]} begins once the cutover is signed off by {PEOPLE[1]}.
{PARTNERS[1]} joins for the Marketo decommissioning in week seven only.

{FILLER}
""",
        )
    )

    parts.append(
        _section(
            7,
            "Risks and Mitigations",
            f"""
The largest risk is the duplicate custom objects inherited from {CLIENTS[2]}.
If the mapping cannot be agreed, {PROJECTS[1]} slips and {PROJECTS[2]} slips
with it. {PEOPLE[4]} maintains the risk register and reviews it weekly with
{PEOPLE[2]} of {PARTNERS[0]}. A second risk is credential availability:
{CLIENTS[1]} has not yet confirmed who owns the Salesforce integration user,
and without it the nightly sync cannot be rebuilt. Escalation for anything
touching {CLIENTS[3]} or {CLIENTS[4]} goes to {PEOPLE[0]} directly, since both
sit outside this phase.

{FILLER}
""",
        )
    )

    parts.append(
        _section(
            8,
            "Acceptance and Sign-off",
            f"""
Acceptance is by written confirmation from {PEOPLE[1]} against the criteria in
section 3. {PARTNERS[0]} provides the runbook and the recorded training. Any
change of scope is approved by {PEOPLE[2]} and countersigned by {PEOPLE[0]}.
The {PROJECTS[3]} review is explicitly excluded from acceptance and will be
scoped separately with {CLIENTS[4]} once this phase closes. Invoicing remains
with {CLIENTS[1]} throughout.

{FILLER}
""",
        )
    )

    return "\n".join(parts).strip()


DOCUMENT = _build_document()


def _service(target: str) -> SanitizationService:
    """A service wired to whichever detector is being measured.

    Everything around the detector is identical in both cases: the same regex
    layer, the same registry, the same residue verification. Only the middle
    layer changes, which is the point of the comparison and of the seam it
    turns on.
    """
    if target == "ner":
        from sanitize.ner_detector import NerDetector

        # The model server is unused when a detector is supplied. Passing the
        # real one anyway keeps the constructor honest about what it needs.
        return SanitizationService(
            model_server=OllamaServer(model="qwen3:1.7b"),
            detector=NerDetector(),
        )

    return SanitizationService(model_server=OllamaServer(model=target))


def run(target: str) -> dict:
    service = _service(target)
    started = time.time()

    try:
        result = service.sanitize(DOCUMENT, label=f"bench {target}")
    except Exception as err:
        elapsed = time.time() - started
        print(f"  {target:<32} FAILED CLOSED after {elapsed:.1f}s")
        print(f"    {type(err).__name__}: {str(err)[:100]}")
        print()
        # Failing closed is safe and unusable. Reported as its own outcome
        # rather than folded into either a pass or a leak.
        return {"target": target, "seconds": elapsed, "verdict": "FAILED CLOSED"}

    elapsed = time.time() - started

    leaked = [name for name in SECRETS if name.lower() in result.text.lower()]
    lost = [name for name in PUBLIC if name not in result.text]
    recall = (len(SECRETS) - len(leaked)) / len(SECRETS)

    verdict = "PASS" if not leaked and not lost else "FAIL"

    print(f"  {target:<32} {verdict}")
    print(f"    time              : {elapsed:.1f}s"
          f"  ({elapsed / (len(DOCUMENT) / 1000):.2f}s per 1k chars)")
    print(f"    recall            : {recall:.0%}"
          f"  ({len(SECRETS) - len(leaked)}/{len(SECRETS)} planted names caught)")
    print(f"    entities found    : {len(result.replacements)}")

    # Over-redaction. Not a failure, but it is a cost: every ordinary word
    # turned into a placeholder is a word the reviewer and the public search
    # no longer have. Listed rather than scored, because whether "Statement of
    # Work" should have been redacted is a judgement.
    planted = {name.lower() for name in SECRETS}
    collateral = sorted(
        literal
        for literal in result.replacements
        if literal.lower() not in planted
    )

    if collateral:
        shown = ", ".join(collateral[:8])
        more = f" (+{len(collateral) - 8} more)" if len(collateral) > 8 else ""
        print(f"    also redacted     : {len(collateral)} -> {shown}{more}")

    if leaked:
        print(f"    LEAKED            : {', '.join(leaked)}")
    if lost:
        print(f"    public tech lost  : {', '.join(lost)}")

    print()

    return {
        "target": target,
        "seconds": elapsed,
        "recall": recall,
        "leaked": len(leaked),
        "lost": len(lost),
        "entities": len(result.replacements),
        "collateral": len(collateral),
        "verdict": verdict,
    }


def _targets(argv: list[str]) -> list[str]:
    if not argv:
        return ["qwen3:8b", "qwen3:1.7b"]

    if argv == ["all"]:
        import json
        import urllib.request

        with urllib.request.urlopen(
            "http://localhost:11434/api/tags", timeout=5
        ) as response:
            payload = json.load(response)

        models = sorted(
            entry["name"]
            for entry in payload.get("models", [])
            # Embedding models cannot answer a prompt.
            if "embedding" not in entry["name"]
        )
        return models + ["ner"]

    return argv


if __name__ == "__main__":
    targets = _targets(sys.argv[1:])

    print(
        f"document: {len(DOCUMENT):,} chars, "
        f"{len(SECRETS)} planted names, {len(PUBLIC)} public names\n"
    )

    results = [run(target) for target in targets]

    print("summary")
    print(
        f"  {'detector':<32} {'verdict':<14} {'time':>9}  {'recall':>7}"
        f"  {'extra':>6}"
    )
    for row in results:
        recall = f"{row['recall']:.0%}" if "recall" in row else "-"
        extra = str(row.get("collateral", "-"))
        print(
            f"  {row['target']:<32} {row['verdict']:<14} "
            f"{row['seconds']:>8.1f}s  {recall:>7}  {extra:>6}"
        )
