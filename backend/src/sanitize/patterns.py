"""Deterministic detection of mechanical identifiers.

This layer exists because the leak gate is zero and a language model is a
judgement, not a guarantee. Everything with a fixed shape is caught here where
the result is reproducible: emails, phone numbers, URLs, keys, and account or
portal identifiers.

The model layer above handles what has no fixed shape, which is names. The two
are complementary and neither is sufficient: regex cannot tell that "Northwind"
is a client, and a model cannot be relied on to catch every occurrence of an
API key.

Precision matters as much as recall here. A pattern that swallows ordinary
numbers would replace every quantity in a budget with a placeholder and destroy
the document for review, so the numeric rules are anchored to a labelling word
rather than matching bare digits.
"""

from __future__ import annotations

import re

from sanitize.model import Entity

EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
)

URL_RE = re.compile(
    r"\bhttps?://[^\s<>\"')\]]+",
    re.IGNORECASE,
)

# Deliberately narrow, and the reasoning is worth keeping.
#
# A general phone pattern cannot be written without matching things that are not
# phone numbers. "2026 09 30" is a date and "1 250 4000" is three columns of a
# budget, and both satisfy any rule loose enough to catch every real number.
# Replacing a date or a cost with [[PHONE_1]] would corrupt exactly the figures
# a reviewer is checking.
#
# So two high-confidence shapes only: an international number carrying its "+",
# and a number introduced by a word that says it is one. A bare local number in
# running prose is not matched, and that is a known, accepted gap rather than an
# oversight.
INTERNATIONAL_PHONE_RE = re.compile(
    r"\+\d[\d\s.()-]{6,20}\d"
)

LABELLED_PHONE_RE = re.compile(
    r"(?:tel|telephone|phone|mobile|cell|fax|whatsapp|call)"
    r"(?:\s*(?:no\.?|number))?\s*[:.]?\s*"
    r"([+\d][\d\s.()-]{6,20}\d)",
    re.IGNORECASE,
)

# Named identifiers only. "portal 4419" is an identifier; "4419" on its own in a
# cost column is a number, and replacing it would be worse than useless.
#
# Two constraints earn their place, and both were added after this pattern
# misbehaved:
#
#   \b after the label, or "hub" matches the start of "HubSpot" and the value
#   group swallows "Spot", rewriting the one product name that has to stay
#   visible for the review to work at all.
#
#   A digit required in the value, or "client name" captures "name" and the
#   sanitizer replaces an ordinary English word wherever it appears.
LABELLED_ID_RE = re.compile(
    r"\b(?:portal|hub|account|tenant|customer|client|org|organisation|"
    r"organization|workspace|instance|subscription|"
    # Tax and registration numbers: "licence 874512" went out unredacted.
    r"licen[cs]e|trn|vat|tax|registration|passport|"
    # A bare "ID", and "is" between label and value: "The HubSpot ID is
    # 482910" and "Their portal is 482910" both went out.
    r"id)\b"
    r"(?:\s*(?:id|no\.?|number|#))?"
    r"\s*(?:is\s+)?[:#=]?\s*"
    r"((?=[A-Za-z0-9_-]{4,})[A-Za-z0-9_-]*\d[A-Za-z0-9_-]*)\b",
    re.IGNORECASE,
)

# Vendor key shapes plus a generic long opaque token. Deliberately narrow: a
# generic "long alphanumeric" rule matches hashes, ids and half of every UUID
# in a technical document.
API_KEY_RE = re.compile(
    r"\b(?:"
    r"pat-[a-z]{2}\d?-[A-Za-z0-9-]{8,}"      # HubSpot private app tokens
    r"|sk-[A-Za-z0-9]{16,}"                   # common secret-key convention
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"          # Slack
    r"|AKIA[0-9A-Z]{16}"                      # AWS access key id
    r"|gh[pousr]_[A-Za-z0-9]{20,}"            # GitHub
    r")\b"
)

# HubSpot record IDs, ruled confidential on 2026-09-14: an ID ties an answer to
# one real record in a client's portal, and Claude never needs the number.
# Only after HubSpot's own field names or an "ID" word, so "the deal 2026
# renewal" keeps its year. Quotes are allowed around the key for JSON
# ('"hs_object_id":88123' went out whole).
RECORD_ID_RE = re.compile(
    r"\b(?:hs_object_id|hs_vid|object_?id|record\s*id|"
    r"(?:contact|deal|company|ticket|object)\s*(?:record\s*)?id)\b"
    r"[\"']?\s*(?:is\s+)?[:#=]?\s*[\"']?"
    r"(\d{3,})\b",
    re.IGNORECASE,
)

# A HubSpot address without its scheme, "app.hubspot.com/contacts/48291034/
# record/0-1/88123", is a public domain to the web-address rule, so the portal
# and the record inside it went out. One pattern per number: detect() keeps
# the first group only.
HUBSPOT_PORTAL_IN_PATH_RE = re.compile(r"hubspot\.com/[\w-]+/(\d{4,})\b", re.IGNORECASE)
HUBSPOT_RECORD_IN_PATH_RE = re.compile(r"/record/\d+-\d+/(\d+)\b")

# Credentials behind their own field label, which is how a real ticket carries
# them: not as a vendor-shaped key but as a block of labelled lines pasted out
# of a payment gateway's dashboard.
#
#   Authorize.net Sandbox credentials:
#     API Login ID: 63PpM7VSCrb
#     Transaction Key: 224Nh69bzQbM76Y4
#     Public Client Key: 9zykAAAA
#
# Found live in the indexed corpus on 2026-09-16. API_KEY_RE matches none of
# these shapes and LABELLED_ID_RE only caught the two carrying the word "ID",
# so a transaction key and a password were going to the writer intact.
#
# One label per line, anchored to that line, because the plural heading
# ("credentials:") names the block while each value sits on its own line with
# its own label. A rule anchored to the heading redacts one token and leaves
# the rest, which is exactly how the first attempt at this failed.
#
# The value constraint is LABELLED_ID_RE's, for the same reason: four or more
# characters with at least one digit. Without it, "Login: see the runbook" and
# "API key: rotate before Friday" redact "see" and "rotate". With it,
# "Terminal ID: 001" and "Bin: 0" stay visible, which is correct: a three-digit
# constant is not a secret on its own and redacting it would poison a technical
# corpus.
LABELLED_CREDENTIAL_RE = re.compile(
    r"\b(?:"
    r"pass(?:word|phrase)?|pwd"
    r"|transaction\s*key|public\s*client\s*key|client\s*key"
    # signature key is a payment gateway's request-signing secret, and it was
    # missed by this pattern AND by the outbound sweep: a live 128-character
    # one sat in the corpus beside the keys below, so the label family has to
    # be the family, not the three labels that happened to be noticed first.
    r"|signature\s*key|signing\s*key|hmac(?:\s*key)?"
    # merchant id and api login id survived only because LABELLED_ID_RE catches
    # the bare word "ID". That is luck, not design, and the outbound backstop
    # missed both, so they are named here too.
    r"|merchant\s*id|api\s*login\s*id|login\s*id"
    r"|secret(?:\s*key)?|api[\s_-]*(?:key|secret)"
    r"|(?:auth|access|bearer|refresh)[\s_-]*token"
    r"|user\s?name|credentials?"
    r")\b"
    r"\s*(?:is\s+)?[:=]\s*"
    r"((?=[^\s]{4,})[^\s]*\d[^\s]*)",
    re.IGNORECASE,
)

# A client named by the field that holds it. The indexed page says what its
# own values are: "Folder: CM" is the client key the ingestion guide calls the
# most reliable client identifier in the workspace, and "End Client" and
# "Agency" are custom fields whose whole purpose is naming a party.
#
# This is what catches a client no detector can recognise on its own. A
# two-letter code (CM, VF, KM) carries no digit, so LABELLED_ID_RE skips it;
# it is not a word, so the encoder has nothing to label; and it reaches the
# client-name list only if somebody remembered to add it, which is how VF and
# KM went out on 2026-09-21 and CM on 2026-09-22 in real-data runs. The label
# is evidence the *text itself* provides, so it needs no dictionary and no
# upkeep, and a client onboarded tomorrow is covered the day their folder
# exists.
#
# The value is the rest of the line: a folder is "BLUESM", an end client is
# "Northwind Traders LLC", and both are one value. `Project` is deliberately
# NOT a label here: it carries the list name, which is a descriptive title
# ("HTP Task List", "Work Orders") far more often than a party, and the real
# client names among them are caught by the encoder already (0 of 9 leaked,
# measured 2026-09-22).
# The fields whose whole purpose is naming a party. The value is the rest of
# the line, whatever shape it takes: an end client is "Northwind Traders LLC"
# and that is one value.
CLIENT_LABEL_RE = re.compile(
    r"^[ \t]*(?:end[ _]?client|client|agency|account)[ \t]*:[ \t]*(\S.*?)[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)

# `Folder` is the client key, but it is not only ever a client: measured over
# 179 real pages on 2026-09-22, 148 folder lines carried 31 distinct values, of
# which 26 were client codes (PARA, DINN, RJC, HTP, VF, CM) and five were
# process folders (`Inbound Marketing`, `Client Onboarding`,
# `Inbound/SummitBound`). Redacting those costs the writer context it should
# have, and worse: a client entity is split into tokens and registered, so
# "Onboarding" and "Inbound" would start disappearing from the body text.
#
# So this rule takes only what the encoder cannot: a code. No whitespace, no
# slash, so "Inbound Marketing" and "Inbound/SummitBound" are left alone. A
# folder that holds a real client's name in words is words, and the encoder
# catches those already (0 of 9 leaked in the same measurement).
FOLDER_CODE_RE = re.compile(
    r"^[ \t]*folder[ \t]*:[ \t]*([A-Za-z0-9][A-Za-z0-9&._-]{0,23})[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)


# Ordered so a longer, more specific match is found before a looser one that
# would otherwise swallow part of it.
PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("identifier", API_KEY_RE),
    ("identifier", LABELLED_CREDENTIAL_RE),
    ("email", EMAIL_RE),
    ("url", URL_RE),
    ("client", CLIENT_LABEL_RE),
    ("client", FOLDER_CODE_RE),
    ("identifier", LABELLED_ID_RE),
    ("identifier", RECORD_ID_RE),
    ("identifier", HUBSPOT_PORTAL_IN_PATH_RE),
    ("identifier", HUBSPOT_RECORD_IN_PATH_RE),
    ("phone", LABELLED_PHONE_RE),
    ("phone", INTERNATIONAL_PHONE_RE),
]


def detect(text: str) -> list[Entity]:
    """Every mechanical identifier in `text`, deduplicated by literal."""
    found: dict[str, Entity] = {}

    for kind, pattern in PATTERNS:
        for match in pattern.finditer(text):
            # A capturing group means the pattern matched a label plus the
            # value; only the value is confidential. "portal 4419" must keep
            # the word "portal" so the sentence still reads.
            literal = (
                match.group(1) if pattern.groups else match.group(0)
            ).strip()

            if not literal or literal.lower() in found:
                continue

            found[literal.lower()] = Entity(
                text=literal,
                kind=kind,
                source="regex",
            )

    return list(found.values())
