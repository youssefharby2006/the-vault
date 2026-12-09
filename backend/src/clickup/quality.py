"""How much a comment thread proves, scored by rule.

The ingestion guide's section 6 is the core ask: submission comments range from
"all associations completed, the majority of issues were contacts lacking the
lifecycle field, here is what was done about them" to "the issue solved as it
was all that they didn't change the correct properties", and The Vault has to
tell them apart rather than ingest both at equal weight. It names four axes:

    specificity     named objects: workflow, property and list names, portal
                    ids, record counts, object types
    verifiability   an artifact: an attachment, a link, a portal reference,
                    a screenshot
    completeness    does it cover what the description asked for
    outcome         does it state a result, or only an activity

and three tiers: high (ingest, extract the practice), medium (ingest, flag as
unverified, follow the artifacts), low (not as practice; keep the metadata).

This is done by rule rather than by a model because the machine this runs on
has no model to judge with (the VM runs an embedder and nothing else), and a
rule is auditable: the header says which axis fired. The rules are crude, and
deliberately conservative in one direction: they hand out `high` rarely, so a
vague thread is far more likely to be under-labelled than over-labelled, and
under-labelling costs a caveat where over-labelling launders a claim.

Each axis scores 0 to 3. The tier is decided on the total with two guards:
nothing is `high` without a stated outcome and named objects, and nothing is
`medium` without either named objects or an artifact, because a long thread
of coordination ("any updates?", "checking now") should not rise on length.
Thresholds were set on the sample in the guide (a 745-character comment naming
objects, changes and open issues scores high; "the issue solved" scores low)
and on the 29-thread sample's shapes, not tuned on any held-out set: there is
none for this, and the point of labelling every tier is that the rule can be
wrong without losing anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from clickup.model import Comment, Task

# HubSpot's own nouns, and the words a build record uses for what it touched.
# Word-boundary matched, plural allowed.
OBJECT_WORDS = (
    "workflow", "property", "properties", "pipeline", "sequence", "template",
    "module", "dashboard", "report", "form", "cta", "list", "segment", "ticket",
    "deal", "contact", "company", "companies", "object", "field", "association",
    "enrollment", "trigger", "integration", "api", "portal", "record", "import",
    "export", "campaign", "email", "landing page", "page", "theme", "hubdb",
    "custom object", "lifecycle", "stage", "webhook", "endpoint", "sync",
    "domain", "subdomain", "dns", "redirect", "sitemap", "schema", "table",
    "column", "chatflow", "bot", "snippet", "quote", "product", "line item",
    "user", "team", "permission", "role", "scope", "token", "app",
)
_OBJECT_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(word) for word in OBJECT_WORDS) + r")s?\b",
    re.IGNORECASE,
)

# A quoted or code-formatted name is almost always a specific object.
_QUOTED_RE = re.compile(r"(?:\"[^\"\n]{3,80}\"|'[^'\n]{3,80}'|`[^`\n]{2,80}`)")
# Counts and identifiers: "1,240 contacts", "portal 48291034", "3 workflows".
_COUNT_RE = re.compile(r"\b\d[\d,]{1,}\b")

_URL_RE = re.compile(r"https?://[^\s)>\]]+", re.IGNORECASE)
_HUBSPOT_URL_RE = re.compile(r"https?://app(?:-eu1)?\.hubspot\.com/", re.IGNORECASE)
_FILENAME_RE = re.compile(
    r"\b[\w\-. ]{1,60}\.(?:pdf|docx?|xlsx?|csv|zip|png|jpe?g|gif|mp4|mov|pptx?|json|html?|txt)\b",
    re.IGNORECASE,
)
_ARTIFACT_WORDS_RE = re.compile(
    r"\b(?:screenshot|screen recording|attached|attachment|see the file|loom)\b",
    re.IGNORECASE,
)

# A result stated in the past. "Working on it" and "will do" are activity.
OUTCOME_WORDS = (
    "completed", "complete", "done", "fixed", "resolved", "deployed", "published",
    "live", "migrated", "created", "built", "configured", "set up", "tested",
    "verified", "confirmed", "delivered", "implemented", "updated", "imported",
    "exported", "cleaned", "merged", "removed", "deleted", "enabled", "disabled",
    "installed", "connected", "mapped", "launched", "finished", "closed out",
    "sent", "shipped", "went live", "is now", "are now", "has been", "have been",
)
_OUTCOME_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(word) for word in OUTCOME_WORDS) + r")\b",
    re.IGNORECASE,
)
_ACTIVITY_ONLY_RE = re.compile(
    r"\b(?:any updates?|working on|will (?:do|update|check|look)|checking|"
    r"following up|bump|pending|waiting on|in progress)\b",
    re.IGNORECASE,
)
# Open items named as such: the strong submission "flags what is still open".
_OPEN_ITEM_RE = re.compile(
    r"\b(?:still open|remaining|outstanding|to be (?:done|confirmed)|next steps?|"
    r"not yet|pending (?:client|approval)|known issue|caveat)\b",
    re.IGNORECASE,
)

_WORD_RE = re.compile(r"[a-z][a-z0-9\-]{3,}")
_STOP_WORDS = frozenset(
    "this that with from have will your what when which they them then than "
    "there their would could should about into over under after before also "
    "been being were where while here just only more most some such very much "
    "please thanks thank need needs want wants make sure like well done task "
    "client clients work order hubspot".split()
)

# The longest single human comment that still reads as a status ping.
SUBSTANTIAL_COMMENT_CHARS = 500


@dataclass(frozen=True)
class Evidence:
    """One thread's score on the four axes, and the tier that follows."""

    tier: str
    specificity: int
    verifiability: int
    completeness: int
    outcome: int
    named_objects: int
    artifacts: int

    @property
    def score(self) -> int:
        return self.specificity + self.verifiability + self.completeness + self.outcome

    def header_lines(self) -> list[str]:
        """What the page says about itself, so the model sees it in the chunk.

        Plain words rather than the numbers: the writer is asked to present a
        low-tier claim as unverified, and "Evidence: low" is what it reads.
        """
        summary = (
            f"Evidence: {self.tier} "
            f"(named objects: {_yes_no(self.specificity)}, "
            f"artifacts: {_yes_no(self.verifiability)}, "
            f"covers the brief: {_yes_partly_no(self.completeness)}, "
            f"states an outcome: {_yes_no(self.outcome)})"
        )
        lines = [summary]
        if self.tier == "low":
            lines.append(
                "This discussion does not show what was built. Treat its claims "
                "as unverified, not as a record of the work."
            )
        elif self.tier == "medium":
            lines.append(
                "This discussion is partly verified. Where it links a file or a "
                "portal object, that is where the detail is."
            )
        return lines

    def metadata(self) -> dict[str, int | str]:
        return {
            "clickup_evidence_tier": self.tier,
            "clickup_evidence_score": self.score,
            "clickup_evidence_specificity": self.specificity,
            "clickup_evidence_verifiability": self.verifiability,
            "clickup_evidence_completeness": self.completeness,
            "clickup_evidence_outcome": self.outcome,
        }


def _yes_no(score: int) -> str:
    return "yes" if score > 0 else "no"


def _yes_partly_no(score: int) -> str:
    return "yes" if score >= 2 else "partly" if score == 1 else "no"


def _band(count: int, one: int, two: int, three: int) -> int:
    return 3 if count >= three else 2 if count >= two else 1 if count >= one else 0


def _content_words(text: str) -> set[str]:
    return {w for w in _WORD_RE.findall(text.lower()) if w not in _STOP_WORDS}


def assess(task: Task, comments: list[Comment]) -> Evidence:
    """Score the thread. `comments` are the human ones, already filtered."""
    texts = [c.text for c in comments if c.text.strip()]
    joined = "\n".join(texts)

    # Specificity: how many distinct object words, quoted names and counts.
    named = len({m.group(0).lower() for m in _OBJECT_RE.finditer(joined)})
    quoted = len(_QUOTED_RE.findall(joined))
    counts = len(_COUNT_RE.findall(joined))
    specificity = _band(named + quoted + counts, 1, 4, 8)

    # Verifiability: a portal link is the strongest artifact in the workspace
    # (the guide measured it as the dominant link host), a filename or a
    # screenshot mention the next, any other link after that.
    portal_links = len(_HUBSPOT_URL_RE.findall(joined))
    other_links = len(_URL_RE.findall(joined)) - portal_links
    files = len(_FILENAME_RE.findall(joined)) + len(_ARTIFACT_WORDS_RE.findall(joined))
    artifacts = portal_links + other_links + files
    if portal_links:
        verifiability = 3 if artifacts >= 3 else 2
    else:
        verifiability = _band(artifacts, 1, 2, 4)

    # Completeness: does the thread use the brief's own words, and does any
    # single comment carry enough text to be a record rather than a ping.
    brief = _content_words(task.description)
    covered = len(brief & _content_words(joined)) / len(brief) if brief else 0.0
    substantial = any(len(text) >= SUBSTANTIAL_COMMENT_CHARS for text in texts)
    completeness = 0
    if covered >= 0.15 or (not brief and substantial):
        completeness += 1
    if covered >= 0.35:
        completeness += 1
    if substantial:
        completeness += 1

    # Outcome: results stated, not activity reported; open items named count
    # in its favour because a strong submission says what is still open.
    results = len(_OUTCOME_RE.findall(joined))
    activity = len(_ACTIVITY_ONLY_RE.findall(joined))
    open_items = len(_OPEN_ITEM_RE.findall(joined))
    outcome = _band(results + open_items, 1, 3, 6)
    if results and activity > results * 2:
        outcome = min(outcome, 1)

    score = specificity + verifiability + completeness + outcome
    if score >= 8 and specificity >= 2 and outcome >= 1:
        tier = "high"
    elif score >= 4 and (specificity >= 1 or verifiability >= 1):
        tier = "medium"
    else:
        tier = "low"

    return Evidence(
        tier=tier,
        specificity=specificity,
        verifiability=verifiability,
        completeness=completeness,
        outcome=outcome,
        named_objects=named + quoted,
        artifacts=artifacts,
    )


def tier_rank(tier: str) -> int:
    """low 0, medium 1, high 2, so tiers compare."""
    return {"low": 0, "medium": 1, "high": 2}.get(tier, 0)
