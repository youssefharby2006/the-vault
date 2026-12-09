"""A model server that never sees a client's names.

Wraps the Claude server used for everything built from ClickUp material
(`/clickup`, `/comments`, `/attachment`). Every prompt goes through the
sanitization gate first: the GLiNER encoder finds the names, the gate swaps
each for a placeholder such as [[CLIENT_1]] and proves the result clean, and
only then is it sent. The answer comes back with placeholders, and the real
names are put back before anyone reads it.

Fail closed. A prompt the gate cannot clean is not sent: `generate` raises
SanitizationFailure, and `stream` says so in one sentence instead of
answering. Nothing falls back to sending the text as it was.

One registry per call, so a placeholder means the same party everywhere in
one prompt and nothing is remembered between calls.

`sanitize_texts` is the one way client text is made safe to send. The writer,
the attachment reader and the question split all go through it: the split
used to call the service directly and skipped everything below, so a phone
number typed into a question went to Claude.

What this file adds around the gate in sanitize/, each found by a red-team
run on 2026-09-14:

- System messages are the product's own rules, never client material
  (generation/prompt_builder.py puts the evidence and the question in the user
  message), so they pass through; redacting them told Claude "You are
  [[PARTNER_1]]". They gain a note saying what the placeholders are, because
  without one Claude wrote "the names appear as placeholders" into answers.
- Text is NFKC-normalised and stripped of invisible characters first. A
  zero-width space inside a name, or full-width letters, carried it past both
  the detector and the residue check.
- A placeholder-shaped string already in the text ("use [[CLIENT_1]] as the
  merge tag") is escaped as a bare number, ⟦1⟧, on the way out and put back
  after, so it can never be restored as somebody's real name.
- Three shapes the patterns miss are added as entities before the gate runs:
  runs of seven or more digits (phone numbers without a +, portal ids, IBAN
  and card digits, tax numbers; real dates excepted), web addresses without a
  scheme, and @mentions.
- `GuardedDetector` loads the shared model once and lets only a few requests
  run it at a time. Concurrent first calls each loaded a copy, and sixteen
  concurrent requests ran the container out of memory.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, replace

from LLM.interface import ModelServer
from LLM.model import GenerationRequest, GenerationResponse, Message
from sanitize import patterns
from sanitize.interface import Detector
from sanitize.model import COMMON_WORDS, Entity, SanitizationFailure
from sanitize.registry import STOPWORDS
from sanitize.service import SanitizationService
from sanitize.verify import substitute

log = logging.getLogger(__name__)

NOT_SENT = (
    "This was not answered: the ClickUp material behind it could not be "
    "sanitized, so it was not sent to Claude."
)

PLACEHOLDER_NOTE = (
    "Names and identifiers in the material have been replaced with placeholders "
    "written as a label and a number in double square brackets, such as "
    "[[CLIENT_n]], [[PERSON_n]] or [[ID_n]]. Each one stands for one real name "
    "or value. Use a placeholder exactly as if it were that name: copy it with "
    "its brackets, and never say that it is a placeholder, expand it, or guess "
    "what it stands for."
)

# How many requests may run the encoder at once. Each long request held about
# 600 MB, and the machine budget is 16 GB for everything.
MAX_CONCURRENT_DETECTIONS = max(1, int(os.environ.get("SANITIZER_MAX_CONCURRENT", "2") or 2))

_INVISIBLE = re.compile("[­᠎​-‏‪-‮⁠-⁤﻿]")
_LITERAL_PLACEHOLDER = re.compile(r"\[\[([A-Z]+_\d+)\]\]")
_ESCAPED_LITERAL = re.compile(r"⟦(\d+)⟧")

# Up to six letters in front, so an IBAN written as one word (AE07...) and
# HubID48291034 are caught whole. "/" separates digits too: "050/123/4567"
# went out.
_DIGIT_RUN = re.compile(r"(?<![\w])[A-Za-z]{0,6}\d(?:[ \-./]?\d){6,}(?![\w])")
# Only a real date is exempt: "Reference 4829-10-34" passed as one.
_DATE = re.compile(
    r"\d{4}[-./](?:0?[1-9]|1[0-2])[-./](?:0?[1-9]|[12]\d|3[01])"
    r"|(?:0?[1-9]|[12]\d|3[01])[-./](?:0?[1-9]|1[0-2])[-./]\d{4}"
)
_BARE_DOMAIN = re.compile(
    r"(?<![\w@.\-])(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+"
    r"(?:com|net|org|io|co|ae|uk|us|sa|eg|qa|kw|bh|om|in|au|ca|de|fr|nl|info|biz|app|dev|ai|me)"
    r"(?![\w\-])",
    re.IGNORECASE,
)
# With the capitalised words after it: "@Grace Liu please QA" sent "Liu".
_MENTION = re.compile(r"(?<![\w@])@[A-Za-z][\w.\-]*\w(?: [A-Z][\w'’\-]*[a-z][\w'’\-]*){0,2}")

_PLACEHOLDER_TOKEN = re.compile(r"\[\[[A-Z]+_\d+\]\]")


def _limit_torch_threads(slots: int) -> None:
    """Split the CPU between the detection slots instead of oversubscribing it.

    torch takes every core per call by default, so two slots ran 32 threads
    on 16 cores and each detection slowed the other.
    """
    try:
        import torch

        wanted = int(os.environ.get("SANITIZER_TORCH_THREADS", "0") or 0)
        torch.set_num_threads(wanted or max(1, (os.cpu_count() or 2) // max(1, slots)))
    except Exception:  # noqa: BLE001 - a missing torch is the detector's error to raise
        pass

# Public services whose addresses are not client material.
PUBLIC_DOMAINS = frozenset({
    "hubspot.com", "hubspot.net", "hs-sites.com", "hsforms.com",
    "hubspotusercontent.com", "hubapi.com", "google.com", "googleapis.com", "gmail.com",
    "clickup.com", "notion.so", "microsoft.com", "office.com", "outlook.com",
    "salesforce.com", "slack.com", "zoom.us", "github.com", "loom.com",
    "figma.com", "zapier.com", "make.com", "calendly.com", "docusign.com",
    "dropbox.com", "shopify.com", "wordpress.com", "linkedin.com",
    "facebook.com", "youtube.com", "x.com", "twitter.com", "instagram.com",
    "apple.com", "amazon.com", "anthropic.com", "openai.com",
    "example.com", "example.org", "example.net",
})


class GuardedDetector:
    """One shared detector, loaded once, run by at most a few requests at a time.

    Also turns any error the detector raises into SanitizationFailure, so every
    caller that refuses on that exception refuses on all of them: a RuntimeError
    used to escape `stream` as a crash instead of the refusal sentence.
    """

    def __init__(self, inner: Detector, limit: int = MAX_CONCURRENT_DETECTIONS):
        self._inner = inner
        self._limit = max(1, limit)
        self._slots = threading.BoundedSemaphore(self._limit)
        self._first = threading.Lock()
        self._warm = False

    def detect(self, text: str) -> list[Entity]:
        try:
            if not self._warm and text.strip():
                with self._first:
                    if not self._warm:
                        _limit_torch_threads(self._limit)
                        found = self._inner.detect(text)
                        self._warm = True
                        return found
            with self._slots:
                return self._inner.detect(text)
        except SanitizationFailure:
            raise
        except Exception as err:
            raise SanitizationFailure(
                reason=f"the detector failed: {type(err).__name__}"
            ) from err


class CombinedDetector:
    """Every detector's entities together, the first one winning on a tie.

    The client-name list goes first, so a listed name keeps its "dictionary"
    source and stays whole even when the encoder found it too.
    """

    def __init__(self, *detectors: Detector):
        self._detectors = detectors

    def detect(self, text: str) -> list[Entity]:
        found: dict[str, Entity] = {}
        for detector in self._detectors:
            for entity in detector.detect(text):
                found.setdefault(entity.key, entity)
        return list(found.values())


def _prepare(text: str, literals: dict[str, int]) -> str:
    """Normalise, strip what hides a name, and escape literal placeholders.

    A literal becomes a bare number, ⟦1⟧, remembered in `literals`, not its own
    label: the detector took "CLIENT_1" inside ⟦CLIENT_1⟧ for a name, and the
    residue check then found it inside the gate's own [[CLIENT_1]] and refused.
    """
    text = _INVISIBLE.sub("", unicodedata.normalize("NFKC", text))
    return _LITERAL_PLACEHOLDER.sub(
        lambda m: f"⟦{literals.setdefault(m.group(0), len(literals) + 1)}⟧", text
    )


def _is_public(domain: str) -> bool:
    host = domain.lower().rstrip(".")
    return any(host == public or host.endswith("." + public) for public in PUBLIC_DOMAINS)


def _supplementary(text: str) -> list[Entity]:
    """What the patterns miss, as entities the gate then replaces."""
    found: list[Entity] = []
    for match in _DIGIT_RUN.finditer(text):
        if not _DATE.fullmatch(match.group()):
            found.append(Entity(text=match.group(), kind="identifier", source="pattern"))
    for match in _BARE_DOMAIN.finditer(text):
        if not _is_public(match.group()):
            found.append(Entity(text=match.group(), kind="url", source="pattern"))
    for match in _MENTION.finditer(text):
        found.append(Entity(text=match.group(), kind="person", source="pattern"))
    return found


def _leftovers(text: str) -> list[Entity]:
    """Identifier shapes still in sanitized text, the placeholders aside."""
    masked = _PLACEHOLDER_TOKEN.sub(" ", text)
    return _supplementary(masked) + patterns.detect(masked)


def _all_tokens(name: str) -> frozenset[str]:
    return frozenset(t for t in re.split(r"[^\w]+", name.lower()) if t)


def _name_tokens(name: str) -> frozenset[str]:
    """The words that make a name a name, without suffixes and ordinary words."""
    return frozenset(
        t for t in _all_tokens(name) if t not in COMMON_WORDS and t not in STOPWORDS
    )


def _alias_note(sanitized: "Sanitized") -> str:
    """Which placeholders in the prompt are one party written two ways.

    Every spelling has its own placeholder so restore is exact, and without
    this Claude counted "Northwind Traders LLC" and "Northwind" as two
    companies. A short form is tied to the one longer name it is part of,
    and to none when it is part of several ("Haddad" in two people's names
    stays ambiguous rather than being guessed).
    """
    present = set(_PLACEHOLDER_TOKEN.findall("\n".join(sanitized.texts)))
    originals = {
        p: o for p, o in sanitized.service.registry.placeholders.items()
        if p in present and p.startswith(("[[CLIENT_", "[[PARTNER_", "[[PERSON_"))
    }
    lines: list[str] = []
    for short, short_name in originals.items():
        # Only a real name can be a short form, but the comparison is on every
        # word: "Northwind" is part of "Northwind Traders LLC", though the
        # suffixes are not what makes it a name.
        if not _name_tokens(short_name):
            continue
        mine = _all_tokens(short_name)
        longer = [
            p for p, o in originals.items()
            if p != short and p.split("_")[0] == short.split("_")[0]
            and mine < _all_tokens(o)
        ]
        if len(longer) == 1:
            lines.append(f"{short} is another way of writing {longer[0]}.")
    return ("\n" + " ".join(lines)) if lines else ""


def _hold_open_escape(text: str) -> tuple[str, str]:
    """Split off a trailing ⟦ that is not closed yet, so it is unescaped whole."""
    start = text.rfind("⟦")
    if start != -1 and "⟧" not in text[start:]:
        return text[:start], text[start:]
    return text, ""


@dataclass
class Sanitized:
    """Client text made safe to send, and what puts the real names back."""

    texts: list[str]
    service: SanitizationService
    literals: dict[str, int]

    def finish(self, text: str) -> str:
        """Real names back, then literal placeholders back as the person wrote them."""
        back = {number: literal for literal, number in self.literals.items()}
        return _ESCAPED_LITERAL.sub(
            lambda m: back.get(int(m.group(1)), m.group(0)), self.service.restore(text)
        )


def sanitize_texts(detector: Detector, texts: list[str]) -> Sanitized:
    """Make `texts` safe to send, as one unit with one set of placeholders.

    Raises SanitizationFailure when that cannot be shown, whatever went wrong.
    """
    literals: dict[str, int] = {}
    try:
        # The detector is named, so the service never builds its own and
        # never needs a model server.
        service = SanitizationService(model_server=None, detector=detector)  # type: ignore[arg-type]
        prepared = [_prepare(text, literals) for text in texts]
        service.seed([e for text in prepared for e in _supplementary(text)])
        cleaned = service.sanitize_many(prepared, label="prompt")

        # A last sweep of what is about to be sent. An encoder span that
        # landed first can split an identifier: "IBAN ae07" taken for a person
        # left the other 19 digits of the account in the text, and the residue
        # check only looks for what was detected. Whatever identifier shape
        # is left is replaced now, or the prompt is refused.
        leftover = [e for text in cleaned for e in _leftovers(text)]
        if leftover:
            service.seed(leftover)
            replacements = {
                e.text: service.registry.mapping_for(e.key)
                for e in leftover
                if service.registry.mapping_for(e.key)
            }
            cleaned = [substitute(text, replacements) for text in cleaned]
            if any(_leftovers(text) for text in cleaned):
                raise SanitizationFailure(reason="identifier-shaped text survived sanitization")
    except SanitizationFailure:
        raise
    except Exception as err:
        raise SanitizationFailure(
            reason=f"the sanitizer could not run: {type(err).__name__}"
        ) from err
    return Sanitized(texts=cleaned, service=service, literals=literals)


class SanitizingServer:
    """`ModelServer` in front of another `ModelServer`. Implements the same."""

    def __init__(self, inner: ModelServer, detector: Detector):
        self._inner = inner
        self._detector = detector

    def _sanitize(self, request: GenerationRequest) -> tuple[GenerationRequest, Sanitized]:
        outgoing = [i for i, m in enumerate(request.messages) if m.role != "system"]
        sanitized = sanitize_texts(
            self._detector, [request.messages[i].content for i in outgoing]
        )
        cleaned = dict(zip(outgoing, sanitized.texts))

        messages = [
            Message(role=m.role, content=cleaned.get(i, m.content))
            for i, m in enumerate(request.messages)
        ]
        note = PLACEHOLDER_NOTE + _alias_note(sanitized)
        if messages and messages[0].role == "system":
            messages[0] = Message(
                role="system", content=f"{messages[0].content}\n\n{note}"
            )
        else:
            messages.insert(0, Message(role="system", content=note))

        clean = GenerationRequest(
            messages,
            max_tokens=request.max_tokens,
            seed=request.seed,
            temperature=request.temperature,
            think=request.think,
        )
        log.info("prompt sanitized: %d name(s) replaced", len(sanitized.service.registry))
        return clean, sanitized

    def generate(self, request: GenerationRequest) -> GenerationResponse:
        clean, sanitized = self._sanitize(request)
        response = self._inner.generate(clean)
        return replace(response, text=sanitized.finish(response.text))

    def stream(self, request: GenerationRequest) -> Iterator[str]:
        try:
            clean, sanitized = self._sanitize(request)
        except SanitizationFailure:
            # The reason can quote what it found, so it is not logged (FR-30).
            log.warning("prompt could not be sanitized; nothing was sent")
            yield NOT_SENT
            return

        # A placeholder can arrive split across pieces ("[[CLI", "ENT_1]]"),
        # and so can an escaped literal ("⟦", "1⟧"), so a partial one of
        # either is held until it is whole.
        registry = sanitized.service.registry
        buffer = ""
        for piece in self._inner.stream(clean):
            buffer += piece
            ready, buffer = registry.split_restorable(buffer)
            ready, held = _hold_open_escape(ready)
            buffer = held + buffer
            if ready:
                yield sanitized.finish(ready)
        if buffer:
            yield sanitized.finish(buffer)

    def health(self) -> bool:
        return self._inner.health()
