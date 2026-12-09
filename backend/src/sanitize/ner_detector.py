"""Finding names by classifying spans instead of writing JSON.

The same job as `SemanticDetector`, done by a different kind of model, behind
the same `Detector` seam.

**Why this exists.** Detection is span extraction: read a window, mark the
pieces that are names. A generative model does that by emitting a JSON list one
token at a time, so its cost scales with how many entities it finds. Measured on
this project, twenty entities in one window is roughly four hundred output
tokens, and on a CPU that is minutes. An encoder scores every span in one
forward pass and emits nothing, so its cost scales with the length of the text
and not with the number of names in it.

**What it cannot know, and what replaces that.** A generative detector is told
in prose that HubSpot is public technology and the client is not, and it applies
judgement per document. An encoder has no such judgement: it will happily label
HubSpot an organisation. The replacement is `PUBLIC_TECHNOLOGY`, a list, which
is worse in one way and better in three:

    worse   a name nobody listed is treated as confidential, so a new
            technology gets redacted until somebody adds it
    better  it is deterministic, so the same document sanitizes the same way
            twice
    better  it is reviewable, and a person can be responsible for it
    better  erring toward redaction is the safe direction for a gate whose
            failure mode is a leak

The same argument says the other half of this belongs in a **client-name
dictionary**: a consultancy knows its own clients, and a name that is looked up
cannot be missed. That is PRD open question 3 and is not this file's business.

**Measured, then defaulted.** `bench/detector_recall.py` on a three-window
document: this passes at 12.4s with every planted name caught and every public
name preserved; qwen3:8b takes 291.1s and loses one public name. So it is the
default when it is available, and the generative detector is what runs when it
is not. See ADR-004.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from sanitize.model import COMMON_WORDS, Entity, SanitizationFailure

log = logging.getLogger(__name__)

#: Default weights. Small is the edge model; base trades size for recall.
DEFAULT_MODEL = "knowledgator/gliner-pii-base-v1.0"

#: What to ask for, and which of the project's kinds each answer becomes.
#:
#: Phrased as the labels a person would use, because that is what a zero-shot
#: encoder is matching against. Several map onto one kind: "consulting firm"
#: and "vendor" are both partners, and the distinction does not survive into
#: the placeholder anyway.
LABELS: dict[str, str] = {
    "company": "client",
    "organization": "client",
    "consulting firm": "partner",
    "vendor": "partner",
    "person": "person",
    # Asked for as well as "person": measured 2026-09-14, a twenty-name
    # attendee list lost eight names to "person" alone and none with these.
    "full name": "person",
    "first name": "person",
    "last name": "person",
    "project name": "project",
    "product name": "brand",
    # Nothing asked for addresses, so every street address went out.
    "address": "address",
    "street address": "address",
}

#: Names that are public technology and must survive sanitization.
#:
#: Not a nicety. The reviewer researches against public documentation, and a
#: sanitized document that says [[BRAND_4]] where it said HubSpot has lost the
#: word the research needs. Matched case-insensitively on the whole span.
PUBLIC_TECHNOLOGY: frozenset[str] = frozenset(
    {
        "hubspot", "salesforce", "google", "google ads", "google analytics",
        "google workspace", "microsoft", "microsoft 365", "outlook", "excel",
        "slack", "aws", "amazon web services", "azure", "gcp", "zapier",
        "clickup", "asana", "jira", "confluence", "notion", "trello",
        "shopify", "wordpress", "mailchimp", "marketo", "pardot", "zendesk",
        "intercom", "stripe", "paypal", "quickbooks", "xero", "sap",
        "netsuite", "oracle", "zoom", "teams", "linkedin", "facebook",
        "meta", "instagram", "x", "twitter", "youtube", "tiktok",
        "snowflake", "databricks", "tableau", "power bi", "looker",
        "segment", "twilio", "sendgrid", "docusign", "dropbox", "figma",
        "github", "gitlab", "openai", "anthropic", "claude", "chatgpt",
        "python", "javascript", "sql", "postgresql", "mysql", "mongodb",
        # Added 2026-09-14 from a red-team run that redacted each of these.
        "the vault", "zoho", "pipedrive", "calendly", "loom", "make",
        "make.com", "typeform", "hotjar", "gong", "aircall", "klaviyo",
        "hootsuite", "canva", "whatsapp", "freshdesk", "monday.com",
        "apple", "tesla", "coca-cola", "gartner", "forrester", "shopify pos",
        "breeze", "breeze copilot", "breeze intelligence", "chatspot",
        "gmail", "google sheets", "google docs", "google drive",
        # Added after the fresh black-box run lost each of these.
        "google analytics 4", "ga4", "meta ads", "linkedin ads",
        "microsoft teams", "knowledge base", "help desk", "sla", "slas",
        "deal stage", "forecast", "playbooks", "association label", "mql",
        "sql", "dkim", "spf", "dmarc", "super admin", "e.164", "emirates id",
        "emirates", "united arab emirates", "jebel ali", "al quoz",
        "dubai marina", "ajman", "ras al khaimah", "fujairah", "دبي", "أبوظبي",
        "abu dhabi", "dubai", "sharjah", "uae", "dubai media city",
        "dubai internet city", "abu dhabi global market", "difc",
        # HubSpot's default deal stages and standard fields. "Closed Won" came
        # back labelled a client in a stage list.
        "closed won", "closed lost", "appointment scheduled",
        "qualified to buy", "presentation scheduled",
        "decision maker bought in", "contract sent", "lifecycle stage",
        "lead status", "deal stage", "deal pipeline", "ticket pipeline",
        "lead scoring", "custom object", "custom objects", "operations hub",
        "ops hub", "content hub", "commerce hub",
    }
    # HubSpot's own products, at every tier, as consultants write them.
    | {
        f"{hub}{tier}"
        for hub in (
            "marketing hub", "sales hub", "service hub", "cms hub",
            "content hub", "operations hub", "data hub", "commerce hub",
            "smart crm", "hubspot crm",
        )
        for tier in ("", " starter", " professional", " pro", " enterprise")
    }
)

#: How long a piece of text handed to the encoder gets to be.
#:
#: Far shorter than the generative detector's 6000, because these models have a
#: few hundred tokens of context and quietly truncate past it. Overlap so a
#: name split across a boundary is whole in one of the two.
WINDOW_CHARS = 1200
WINDOW_OVERLAP = 200


#: The loaded weights, shared by every detector in the process.
#:
#: SanitizationService is constructed per request, in five places. Without this
#: each one would load the model again, which is seconds of CPU per request for
#: a file that has not changed. Keyed by model name so a second configuration
#: does not silently get the first one's weights.
_LOADED: dict[str, object] = {}

#: Whether the encoder can run without downloading anything. Probed once,
#: because the answer cannot change inside a process and the probe touches the
#: filesystem.
_AVAILABLE: bool | None = None


def encoder_available(model: str = DEFAULT_MODEL) -> bool:
    """Whether this can run offline, right now.

    Two conditions: the package is installed, and the weights are already on
    the machine. The second matters for NFR-7: a detector that would reach
    Hugging Face on first use is not an offline detector, and discovering that
    during a review is the wrong time.

    A false answer is not an error. It means the generative detector runs
    instead, which is slower and was the only option until recently.
    """
    global _AVAILABLE

    if _AVAILABLE is not None:
        return _AVAILABLE

    _AVAILABLE = False

    try:
        import gliner  # noqa: F401
        from huggingface_hub import snapshot_download

        snapshot_download(model, local_files_only=True)
        _AVAILABLE = True
    except Exception as error:
        log.info(
            "encoder detector unavailable (%s), using the generative detector",
            type(error).__name__,
        )

    return _AVAILABLE


@dataclass(frozen=True)
class NerSettings:
    model: str = DEFAULT_MODEL
    #: Below this, a span is not reported. Lower catches more and redacts more;
    #: for a gate whose failure mode is a leak, low is the safe direction.
    #: Measured 2026-09-14 with the name and address labels: 0.35 caught 10 of
    #: 20 names in an attendee list, no Arabic names and no addresses; 0.15
    #: caught all of them. What it adds is mostly generic nouns, which
    #: COMMON_WORDS then drops.
    threshold: float = 0.15
    window_chars: int = WINDOW_CHARS
    window_overlap: int = WINDOW_OVERLAP


class NerDetector:
    """A zero-shot encoder that labels spans. Implements `Detector`.

    The model is loaded once, on the first call rather than in the constructor,
    so building one of these is free and a process that never sanitizes never
    pays for the weights.
    """

    def __init__(self, settings: NerSettings | None = None):
        self._settings = settings or NerSettings()
        self._model = None

    def _load(self):
        if self._model is not None:
            return self._model

        cached = _LOADED.get(self._settings.model)
        if cached is not None:
            self._model = cached
            return cached

        try:
            from gliner import GLiNER
        except ImportError as error:  # pragma: no cover - install-time
            raise SanitizationFailure(
                reason="the NER detector is not installed"
            ) from error

        try:
            model = GLiNER.from_pretrained(self._settings.model)
        except Exception as error:
            # Offline integrity (NFR-7): the weights must already be cached on
            # the machine. Failing loudly here is right; a detector that
            # silently returns nothing fails open.
            raise SanitizationFailure(
                reason=f"the NER detector could not load: {type(error).__name__}"
            ) from error

        _LOADED[self._settings.model] = model
        self._model = model
        return model

    def detect(self, text: str) -> list[Entity]:
        if not text.strip():
            return []

        model = self._load()
        windows = _windows(
            text, self._settings.window_chars, self._settings.window_overlap
        )
        labels = list(LABELS)

        try:
            batched = _predict(model, windows, labels, self._settings.threshold)
        except Exception as error:
            raise SanitizationFailure(
                reason=f"the NER detector could not run: {type(error).__name__}"
            ) from error

        found: dict[str, Entity] = {}

        for window, spans in zip(windows, batched):
            for span in _merge_adjacent(spans, window):
                entity = _entity(_complete(span, window))
                if entity is not None:
                    found.setdefault(entity.key, entity)

        # Short list items the first pass did not cover, each read on its own.
        # In a dense list the encoder's confidence sinks: "Mei-Ling Tsao" scored
        # 0.14 as the sixteenth of twenty attendees, and 0.80 alone.
        items = _uncovered_items(text, found)
        if items:
            try:
                again = _predict(model, items, labels, self._settings.threshold)
            except Exception as error:
                raise SanitizationFailure(
                    reason=f"the NER detector could not run: {type(error).__name__}"
                ) from error
            for item, spans in zip(items, again):
                for span in _merge_adjacent(spans, item):
                    entity = _entity(_complete(span, item))
                    if entity is not None:
                        found.setdefault(entity.key, entity)

        return list(found.values())


_NAME_WORD = re.compile(r"[^\W\d_][\w'’\-]*")

# Words that open a sentence or address someone, never part of the name after.
_NOT_A_NAME = frozenset({
    "the", "a", "an", "and", "or", "with", "from", "to", "for", "by", "at",
    "please", "call", "ask", "cc", "dear", "hi", "hello", "thanks", "thank",
    "attendees", "owner", "signed", "approved", "met",
})


def _complete(span: dict, window: str) -> dict:
    """The span grown to whole words, and a person's span to the whole name.

    At the low threshold the encoder returns pieces of words ("lumn" from
    "column", "Deshm" from "Deshmukh"); grown to the whole word, an ordinary
    word is then dropped as one and a name is caught whole. And it labels a
    first and a last name separately, missing one of the two in a long list,
    so a person's span takes in the capitalised words right beside it.
    """
    start, end = span.get("start"), span.get("end")
    if not isinstance(start, int) or not isinstance(end, int) or not 0 <= start < end <= len(window):
        return span

    while start > 0 and window[start - 1].isalnum():
        start -= 1
    while end < len(window) and window[end].isalnum():
        end += 1

    if LABELS.get(str(span.get("label", ""))) == "person":
        start, end = _grow_name(window, start, end)

    return {**span, "text": window[start:end]}


# Lowercase joining words inside a name. "Khalid bin Sultan Al Qasimi" was
# caught as "Khalid" and sent the family name, the identifying part.
_PARTICLES = frozenset({
    "bin", "bint", "binti", "ibn", "abu", "abou", "bu", "umm", "al", "el",
    "ben", "van", "von", "de", "da", "del", "di",
})

# Arabic words that stop a name: prepositions, "and", titles, company words.
_ARABIC_NOT_A_NAME = frozenset({
    "من", "في", "عن", "إلى", "الى", "على", "مع", "و", "السيد", "السيدة",
    "الأستاذ", "الدكتور", "شركة", "مجموعة", "مؤسسة", "مدير",
})


def _is_arabic(word: str) -> bool:
    return bool(word) and "؀" <= word[0] <= "ۿ"


def _grow_name(window: str, start: int, end: int) -> tuple[int, int]:
    """A person's span, extended over the name words and particles beside it."""
    word = _NAME_WORD.pattern
    for _ in range(4):
        before = re.search(r"(" + word + r") $", window[:start])
        if before and _could_be_name(before.group(1)):
            start = before.start(1)
            continue
        if before and before.group(1).lower() in _PARTICLES:
            further = re.search(r"(" + word + r") $", window[: before.start(1)])
            if further and _could_be_name(further.group(1)):
                start = further.start(1)
                continue
        break
    for _ in range(4):
        after = re.match(r" (" + word + r")", window[end:])
        if after and _could_be_name(after.group(1)):
            end += after.end(1)
            continue
        if after and after.group(1).lower() in _PARTICLES:
            further = re.match(r" (" + word + r")", window[end + after.end(1):])
            if further and _could_be_name(further.group(1)):
                end += after.end(1) + further.end(1)
                continue
        break
    return start, end


# Kinds whose neighbouring spans are one name when nothing but a space
# separates them. "Teams Hospitality" came back as two spans, one dropped as a
# public tool and one as an ordinary word, and the client went out whole.
_ORG_KINDS = frozenset({"client", "partner"})
_MERGE_KINDS = frozenset({"client", "partner", "brand"})


def _merge_adjacent(spans: list[dict], window: str) -> list[dict]:
    placed = sorted(
        (s for s in spans if isinstance(s.get("start"), int) and isinstance(s.get("end"), int)),
        key=lambda s: s["start"],
    )
    unplaced = [s for s in spans if s not in placed]
    merged: list[dict] = []
    for span in placed:
        if merged:
            last = merged[-1]
            kinds = {LABELS.get(str(last.get("label", ""))), LABELS.get(str(span.get("label", "")))}
            gap = window[last["end"]:span["start"]]
            # Only when a company span would not survive on its own. Merging
            # every neighbour glued "HubSpot" and "Salesforce" onto the client
            # beside them, and the tool's name was redacted with it.
            orphaned = any(
                LABELS.get(str(s.get("label", ""))) in _ORG_KINDS and _entity(s) is None
                for s in (last, span)
            )
            if kinds <= _MERGE_KINDS and kinds & _ORG_KINDS and gap in ("", " ") and orphaned:
                end = max(last["end"], span["end"])
                label = last["label"] if LABELS.get(str(last.get("label", ""))) in _ORG_KINDS else span["label"]
                merged[-1] = {**last, "label": label, "end": end, "text": window[last["start"]:end]}
                continue
        merged.append(span)
    return merged + unplaced


_LIST_ITEM = re.compile(r"[^,;:\n•|()]+")

#: Most list items one call re-reads. They are short, so this is cheap; the
#: bound is for a document that is one long list.
MAX_SECOND_PASS_ITEMS = 50


def _uncovered_items(text: str, found: dict[str, Entity]) -> list[str]:
    """Short capitalised list items that nothing found so far covers."""
    known = {
        token
        for entity in found.values()
        for token in re.split(r"[^\w]+", entity.text.lower())
        if token
    }
    items: list[str] = []
    seen: set[str] = set()

    # " / ", " - ", "&" and tabs separate list items too: a slash-separated
    # attendee list was one item too long to re-read.
    listed = re.sub(r"\s[/\-–—&]\s|\t", ",", text)

    for match in _LIST_ITEM.finditer(listed):
        item = match.group().strip(" .\t\"'")
        words = item.split()
        if not 1 <= len(words) <= 4 or item.lower() in seen:
            continue
        if not all(word[:1].isupper() for word in words):
            continue
        if item.lower() in PUBLIC_TECHNOLOGY:
            continue
        tokens = [t for t in re.split(r"[^\w]+", item.lower()) if t]
        # A tool's name inside an item does not make it public: "Notion Health"
        # is a client.
        if not tokens or all(
            t in known or t in COMMON_WORDS or t in _NOT_A_NAME or t.isdigit()
            for t in tokens
        ):
            continue
        seen.add(item.lower())
        items.append(item)
        if len(items) >= MAX_SECOND_PASS_ITEMS:
            return items

    # Short Arabic lines, each on its own. Arabic has no capitals, so the
    # list rule above never picks them up, and a name in an Arabic line deep
    # in a long English document went out whole.
    for line in text.splitlines():
        line = line.strip()
        if not line or len(line) > 300 or line.lower() in seen:
            continue
        if not any("؀" <= char <= "ۿ" for char in line):
            continue
        tokens = [t for t in re.split(r"[^\w]+", line.lower()) if t]
        if all(t in known or t in COMMON_WORDS or t.isdigit() for t in tokens):
            continue
        seen.add(line.lower())
        items.append(line)
        if len(items) >= MAX_SECOND_PASS_ITEMS:
            break

    return items


def _could_be_name(word: str) -> bool:
    lowered = word.lower()
    if (
        lowered in COMMON_WORDS
        or lowered in _NOT_A_NAME
        or lowered in PUBLIC_TECHNOLOGY
        or lowered in _ARABIC_NOT_A_NAME
    ):
        return False
    # Arabic has no capitals: an Arabic word beside a name is taken as part
    # of it, which errs towards redaction.
    return word[:1].isupper() or _is_arabic(word)


#: How many windows go to the encoder in one call. All of a 40,000-character
#: document at once held its activations for every window together, and a
#: 16-request load test reached 6.9 GB. The same spans, a bounded peak.
PREDICT_BATCH = 8


def _predict(model, texts: list[str], labels: list[str], threshold: float) -> list:
    spans: list = []
    for start in range(0, len(texts), PREDICT_BATCH):
        spans.extend(
            model.batch_predict_entities(
                texts[start : start + PREDICT_BATCH], labels, threshold=threshold
            )
        )
    return spans


_IDENTIFIER_NAME = re.compile(
    # snake_case and lowerCamelCase: HubSpot's internal property names
    # (lifecycle_stage, hs_pipeline_stage, dealId, portalId), not names.
    r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+|[a-z]+(?:[A-Z][a-z0-9]*)+"
)
_AMOUNT = re.compile(
    # Ruled 2026-09-14: amounts stay visible.
    r"(?:AED|USD|EUR|GBP|SAR|QAR|KWD|EGP|\$|€|£)\s?[\d.,]+\s?[kKmM]?",
    re.IGNORECASE,
)


def _entity(span: dict) -> Entity | None:
    literal = str(span.get("text", "")).strip()
    kind = LABELS.get(str(span.get("label", "")), "brand")

    # A span that is only punctuation is a tokenizer artefact.
    if not any(char.isalnum() for char in literal):
        return None

    # Shorter than three characters is noise ("IT" became an entity and every
    # "it" in the text went with it), except a two-letter surname written as
    # one: "Ng", "Wu" and "Li" went out. Title case only, so "IT" stays out.
    if len(literal) < 3 and not (
        kind == "person" and len(literal) == 2 and literal.isalpha()
        and literal[0].isupper() and literal[1].islower()
    ):
        return None

    if literal.lower() in PUBLIC_TECHNOLOGY:
        return None

    if _IDENTIFIER_NAME.fullmatch(literal) or _AMOUNT.fullmatch(literal):
        return None

    # Ordinary words only: "three sales reps", "Q4 review", "June", "CFO".
    # A single word always; several words only when the encoder did not call
    # them a company or a person. Applied to every span, it discarded "Capital
    # Ventures" and "Marine Logistics Group" after the encoder had found them.
    # Not public tool names: counting those as ordinary dropped "Notion Health"
    # and "Zoom Dental", clients named after a tool.
    tokens = [token for token in re.split(r"[^\w]+", literal.lower()) if token]
    if tokens and all(token in COMMON_WORDS or token.isdigit() for token in tokens):
        if len(tokens) == 1 or kind not in {"client", "partner", "person"}:
            return None

    # A product phrase built from public tool names and ordinary words, such
    # as "HubSpot seat list", "Sales Hub onboarding" or "lifecycle stage
    # backfill", is not a name. Only when it is not labelled a company or a
    # person: "Notion Health" and "Zoom Dental" are clients named after a
    # tool, and dropping them regardless leaked both.
    if kind not in {"client", "partner", "person"} and len(tokens) > 1:
        if all(
            token in COMMON_WORDS or token in PUBLIC_TECHNOLOGY or token.isdigit()
            for token in tokens
        ) or any(literal.lower().startswith(p + " ") for p in PUBLIC_TECHNOLOGY):
            return None

    return Entity(text=literal, kind=kind, source="ner")


def _windows(text: str, size: int, overlap: int) -> list[str]:
    if len(text) <= size:
        return [text]

    # Cut on whitespace, not at a fixed character. A window that began or
    # ended mid-word handed the encoder "lumn", "operty" and "three sales re",
    # and a span at the window's edge cannot be grown past it. Each window
    # still ends where a later one overlaps it, so a name near a cut is whole
    # in one of the two.
    windows: list[str] = []
    start = 0

    while True:
        end = min(len(text), start + size)
        if end < len(text):
            space = max(text.rfind(" ", start, end), text.rfind("\n", start, end))
            if space > start + size // 2:
                end = space
        windows.append(text[start:end])
        if end >= len(text):
            return windows

        resume = max(start + 1, end - overlap)
        spaces = [i for i in (text.find(" ", resume, end), text.find("\n", resume, end)) if i != -1]
        start = min(spaces) + 1 if spaces else resume
