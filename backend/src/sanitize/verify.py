"""Prove the text is clean, or refuse to send it.

Two checks, and they answer different questions.

`find_residue` asks whether everything we detected actually got replaced. It is
the safety net under substitution: an entity whose spelling varies, a regex that
matched a longer span than the registry key, an ordering bug where one
replacement re-introduced another. Anything it finds is a bug in this package,
and it must stop the send rather than be logged and ignored.

`unsafe_tokens` asks a different question: does the text still contain something
that looks confidential regardless of what we detected. It is deterministic and
independent of the model, so it catches the case that matters most, which is the
detector quietly missing something with an obvious shape.

Neither can prove the absence of every contextual clue, and neither tries. The
agreed boundary is direct identifiers.
"""

from __future__ import annotations

import re

from sanitize.model import Entity

# Word-ish boundaries that still fire inside possessives and punctuation, so
# "Northwind's" counts as residue of "Northwind". Only a letter or a digit
# continues a word: with "-" and "_" counted as word characters,
# "Quillmark-owned" and "corvanta_sow_v3.docx" were neither replaced nor
# caught by the residue check, and went out.
BOUNDARY = r"(?<![^\W_])(?:{})(?![^\W_])"

_PLACEHOLDER = re.compile(r"\[\[[A-Z]+_\d+\]\]")

# Shapes that should never survive sanitization, checked independently of what
# the detectors reported.
OUTBOUND_CHECKS: list[tuple[str, re.Pattern[str]]] = [
    (
        "email address",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ),
    (
        "api key",
        re.compile(
            r"\b(?:pat-[a-z]{2}\d?-[A-Za-z0-9-]{8,}|sk-[A-Za-z0-9]{16,}"
            r"|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
            r"|gh[pousr]_[A-Za-z0-9]{20,})\b"
        ),
    ),
    # A credential behind its own field label, the shape a pasted gateway
    # dashboard block has. Checked here as well as detected in patterns.py
    # because this list is the deterministic backstop: if the detector misses
    # one, the send is refused rather than leaking it. The value constraint
    # matches patterns.LABELLED_CREDENTIAL_RE, so the two agree on what counts.
    (
        "labelled credential",
        re.compile(
            r"\b(?:pass(?:word|phrase)?|pwd"
            r"|transaction\s*key|public\s*client\s*key|client\s*key"
            r"|signature\s*key|signing\s*key|hmac(?:\s*key)?"
            r"|merchant\s*id|api\s*login\s*id|login\s*id"
            r"|secret(?:\s*key)?|api[\s_-]*(?:key|secret)"
            r"|(?:auth|access|bearer|refresh)[\s_-]*token"
            r"|user\s?name|credentials?)\b"
            r"\s*(?:is\s+)?[:=]\s*"
            r"(?=[^\s]{4,})[^\s]*\d[^\s]*",
            re.IGNORECASE,
        ),
    ),
]


def find_residue(text: str, entities: list[Entity]) -> list[str]:
    """Detected entities that are still present after substitution."""
    residue: list[str] = []

    # The gate's own placeholders are not residue. With "_" as a word break,
    # a detected "URL" or "ID" (the prompt builder's own labels) matched
    # inside [[URL_1]] and refused nearly every ClickUp prompt.
    text = _PLACEHOLDER.sub(" ", text)

    for entity in entities:
        literal = entity.text.strip()
        if not literal:
            continue

        pattern = re.compile(
            BOUNDARY.format(re.escape(literal)),
            re.IGNORECASE,
        )

        if pattern.search(text):
            residue.append(literal)

    return residue


def unsafe_tokens(text: str) -> list[str]:
    """Confidential-looking shapes still in the text, whoever put them there.

    The gate's own placeholders are masked first, for the same reason
    `find_residue` masks them: `[[ID_9]]` contains a digit, so a credential
    rule looking for a value of four or more characters with a digit in it
    matches the very thing that proves the value was replaced. Without this,
    "Transaction Key: [[ID_9]]" reads as a leak and a correctly sanitized
    prompt is refused. That bug has been here before, in the residue check,
    and it refused nearly every ClickUp prompt.
    """
    masked = _PLACEHOLDER.sub(" ", text)

    findings: list[str] = []

    for label, pattern in OUTBOUND_CHECKS:
        if pattern.search(masked):
            findings.append(label)

    return findings


def substitute(text: str, replacements: dict[str, str]) -> str:
    """Replace every entity with its placeholder.

    Longest first. "Northwind Traders" and "Northwind" are both registered, and
    replacing the short one first would leave "[[CLIENT_1]] Traders", which
    still names the company and no longer matches the long form.

    One pass over the text with a single alternation, so a placeholder inserted
    by one replacement can never be matched and mangled by the next.
    """
    if not replacements:
        return text

    ordered = sorted(replacements, key=len, reverse=True)
    pattern = re.compile(
        BOUNDARY.format("|".join(re.escape(literal) for literal in ordered)),
        re.IGNORECASE,
    )

    lookup = {literal.lower(): placeholder for literal, placeholder in replacements.items()}

    return pattern.sub(
        lambda match: lookup.get(match.group(0).lower(), match.group(0)),
        text,
    )
