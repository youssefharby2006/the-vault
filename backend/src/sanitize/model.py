"""Types for sanitization.

Lives outside review/ because sanitizing outbound text is a system capability
rather than a review concept: the PRD asks for it on the fallback query too
(FR-12). The reviewer is simply its first caller.

The vocabulary is deliberately about *role*, not entity type. Whether a company
name is confidential does not depend on it being a company; it depends on
whether that company is a party to this engagement. Emirates as the client is
confidential. Emirates named as a public airline in an unrelated example is not.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Placeholder shape. Double brackets on purpose: single brackets are already the
# citation marker in generated answers ("[1]"), and a placeholder that could be
# mistaken for a citation would be rendered as one.
PLACEHOLDER_TEMPLATE = "[[{prefix}_{number}]]"

# What a detected entity is replaced by. The prefix survives into Claude's
# reasoning, so it has to read as the thing it stands for: a model handles
# "[[CLIENT_1]] committed to a deadline" far better than an opaque token.
KIND_PREFIXES = {
    "client": "CLIENT",
    "person": "PERSON",
    "partner": "PARTNER",
    "project": "PROJECT",
    "brand": "BRAND",
    "email": "EMAIL",
    "phone": "PHONE",
    "url": "URL",
    "identifier": "ID",
    "address": "ADDRESS",
}

# Words that are never a name on their own and never a distinctive piece of
# one. A span made only of these is not an entity (the encoder labelled "three
# sales reps", "Q4 review" and "June" as names), and a name is never split into
# one of these as a short form (registering "Health" from "Meridel Health"
# replaced "health score" everywhere). A client whose whole name is one of
# these words is not caught by the encoder and needs the client-name list.
COMMON_WORDS = frozenset({
    # time
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december", "jan", "feb", "mar", "apr",
    "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "monday",
    "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "q1", "q2", "q3", "q4", "h1", "h2", "week", "month", "quarter", "year",
    # roles and people words
    "owner", "manager", "admin", "administrator", "team", "director", "head",
    "ceo", "cfo", "coo", "cto", "cmo", "vp", "rep", "reps", "staff",
    "consultant", "consultants", "client", "clients", "customer", "customers",
    "user", "users", "agent", "agents", "member", "members", "stakeholder",
    # business and HubSpot vocabulary
    "sales", "marketing", "service", "support", "success", "operations",
    "finance", "billing", "reporting", "project", "projects", "phase",
    "stage", "lifecycle", "pipeline", "deal", "deals", "lead", "leads",
    "contact", "contacts", "ticket", "tickets", "workflow", "workflows",
    "sequence", "sequences", "dashboard", "dashboards", "report", "reports",
    "migration", "plan", "audit", "data", "cleanup", "job", "review", "sow",
    "msa", "nda", "rfp", "kpi", "roi", "abm", "crm", "cms", "api", "seo",
    "chatbot", "widget", "booking", "form", "forms", "campaign", "campaigns",
    "template", "templates", "property", "object", "objects", "custom",
    "record", "records", "scoring", "score", "model", "pricing", "renewal",
    "quote", "quotes", "invoice", "invoices", "staging", "production",
    "sandbox", "portal", "integration", "integrations", "app", "apps",
    "private", "qualified", "status", "check", "final", "draft", "update",
    "meeting", "meetings", "kickoff", "onboarding", "training", "launch",
    "new", "one", "two", "three", "four", "five", "last", "first", "next",
    "duplicate", "stages", "follow", "up", "task", "tasks", "column",
    "columns", "row", "rows", "closed", "won", "lost", "sale", "store",
    "renewals", "workshop", "workshops", "deck", "decks", "facing", "migrate",
    "budget", "roadmap", "account", "accounts", "demo", "chat", "blog",
    "domain", "domains", "procurement", "broker", "kit", "per", "their",
    "paused", "list", "lists", "file", "files", "folder", "doc", "docs",
    "prod", "database", "name", "front", "desk", "reach", "her", "his",
    "ops", "emails", "rebuilt", "bearer", "eu1", "app-eu1", "hs-sites",
    "attendees", "stakeholders", "in", "progress", "description", "urgent",
    "okr", "okrs", "operation", "move", "email", "mobile", "kontakt",
    "hotels", "hospitality", "pharmaceuticals",
    "dear", "sir", "madam", "mr", "mrs", "ms", "regards", "mon", "tue",
    "wed", "thu", "fri", "sat", "forecast", "playbook", "playbooks",
    # HubSpot's internal property names, tiers and deal stages, which the
    # encoder labelled in realistic tasks.
    "firstname", "lastname", "lifecyclestage", "hs_object_id", "dataset",
    "companies", "conversations", "revops", "pipelines", "contract", "sent",
    "enterprise", "starter", "pro", "professional", "appointment",
    "scheduled", "presentation", "decision", "maker", "bought", "in",
    "company", "rebuild", "reviewer", "reviewers", "approver", "assignee",
    # The prompt builder's own labels: redacting them turned "URL:" into an
    # entity that then matched inside [[URL_1]].
    "title", "url", "evidence", "question", "source", "type", "reviewed",
    "id", "person", "field", "fields",
    # Found by the final red team: languages, answers, roles, page words.
    "yes", "no", "arabic", "english", "passport", "director", "hopeful",
    "landing", "page", "security", "connector", "default", "aed", "usd",
    # HubSpot's internal stage and property names.
    "salesqualifiedlead", "marketingqualifiedlead", "contractsent",
    "closedwon", "closedlost", "appointmentscheduled", "qualifiedtobuy",
    "presentationscheduled", "decisionmakerboughtin", "hubdb", "erp", "sso",
    # the same, in Arabic: client, company, linking, system, accounting,
    # the person responsible
    "العميل", "شركة", "ربط", "النظام", "المحاسبي", "المسؤول",
    # industry words that end company names
    "clinic", "clinics", "dental", "medical", "veterinary", "orthopaedics",
    "hospital", "hospitals", "pharma", "care", "health", "marine", "lab",
    "labs", "food", "foods", "logistics", "digital", "supply", "textiles",
    "insurance", "brokers", "aerospace", "studio", "precision", "outdoor",
    "skincare", "bank", "properties", "realty", "estates", "motors", "media",
    "tech", "systems", "energy", "capital", "ventures", "brewery",
    "brauerei", "winery", "borház", "group",
})

DEFAULT_PREFIX = "REDACTED"


@dataclass(frozen=True)
class Entity:
    """One confidential string found in a document.

    `text` is the literal that appeared. `source` records which layer found it,
    because a regex hit is deterministic and an LLM hit is a judgement, and the
    two deserve different trust when something goes wrong.
    """

    text: str
    kind: str
    source: str

    @property
    def key(self) -> str:
        """How two spellings of one entity are recognised as the same thing."""
        return " ".join(self.text.lower().split())


@dataclass
class SanitizedText:
    """Text with every detected entity replaced, and the mapping to undo it."""

    text: str
    replacements: dict[str, str] = field(default_factory=dict)


@dataclass
class SanitizationFailure(Exception):
    """Text could not be made safe to send, so it must not be sent.

    Raised rather than returned. Sanitization is the one place in this codebase
    where a silent partial result is worse than an error: a document that is
    90% clean still names the client.
    """

    reason: str
    residue: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        if self.residue:
            return f"{self.reason} ({len(self.residue)} unresolved)"
        return self.reason
