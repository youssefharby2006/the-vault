"""The sanitization pipeline.

    raw text
       -> regex detection            deterministic, mechanical identifiers
       -> local model detection      names, only ever on this machine
       -> review-wide registry       one placeholder per entity, everywhere
       -> deterministic substitution longest match first, single pass
       -> residue verification       every detected entity actually replaced
       -> outbound safety check      nothing confidential-shaped survives
       -> safe to send

Every stage can refuse. Refusing raises SanitizationFailure and the caller does
not send the text, which is what "fail closed" means here: the review loses one
document rather than the client losing their confidentiality.

The registry is shared across a whole review, so the same company carries the
same placeholder in every file and the cross-document stage can tell that two
documents are talking about one party.
"""

from __future__ import annotations

import logging

from config import SANITIZER_DETECTOR
from LLM.interface import ModelServer
from sanitize import patterns
from sanitize.detector import SemanticDetector
from sanitize.interface import Detector
from sanitize.ner_detector import NerDetector, encoder_available
from sanitize.model import Entity, SanitizationFailure, SanitizedText
from sanitize.registry import EntityRegistry
from sanitize.verify import find_residue, substitute, unsafe_tokens
from review.model import ReviewDocument
from dataclasses import replace

log = logging.getLogger(__name__)


def default_detector(model_server: ModelServer) -> Detector:
    """Which detector runs when a caller does not name one.

    `SANITIZER_DETECTOR` decides, and it defaults to picking the encoder when
    its weights are on the machine. Measured rather than assumed: on a
    three-window document the encoder caught every planted name in 12.4s and
    preserved every public technology name, against 291.1s and one lost name
    for qwen3:8b. See ADR-004.

    The generative path is not a lesser mode. It is what ran before, it stays
    tested, and it is what runs on a machine where the weights were never
    cached. `encoder_available` will not reach the network to answer, so a
    deployment that is offline by design gets a fallback rather than a stall.

    `encoder` is the setting for a deployment that has decided: it fails rather
    than quietly running the slow path, because a gate that silently changes
    which model guards it is a gate nobody can reason about.
    """
    if SANITIZER_DETECTOR == "generative":
        return SemanticDetector(model_server)

    if SANITIZER_DETECTOR == "encoder":
        return NerDetector()

    return NerDetector() if encoder_available() else SemanticDetector(model_server)


class SanitizationService:
    """Makes text safe to send outward, and puts the names back on the way in.

    `model_server` MUST be local. This component is the one that reads raw
    client material, so handing it a hosted backend would defeat the entire
    exercise. api.py constructs a dedicated Ollama server for it rather than
    reusing the shared generation backend, which is configurable to Claude.
    """

    def __init__(
        self,
        model_server: ModelServer,
        registry: EntityRegistry | None = None,
        detector: Detector | None = None,
    ):
        # `is None`, not `or`. EntityRegistry defines __len__, so an empty one
        # is falsy, and `registry or EntityRegistry()` silently threw away the
        # caller's registry and built a fresh one. That is precisely the case
        # that matters: a review passes a new, empty registry, and discarding
        # it would give the same client a different placeholder in every
        # document while looking like it worked.
        self._registry = EntityRegistry() if registry is None else registry
        self._detector = (
            default_detector(model_server) if detector is None else detector
        )

    @property
    def registry(self) -> EntityRegistry:
        return self._registry

    def sanitize(self, text: str, *, label: str = "text") -> SanitizedText:
        """Return `text` with every detected identifier replaced.

        Raises SanitizationFailure when the result cannot be shown to be clean.
        """
        if not text.strip():
            return SanitizedText(text=text, replacements={})

        entities = self._detect(text)
        expanded = self._registry.register(entities)

        replacements = {
            entity.text: self._registry.mapping_for(entity.key)
            for entity in expanded
            if self._registry.mapping_for(entity.key)
        }

        cleaned = substitute(text, replacements)

        residue = find_residue(cleaned, expanded)
        if residue:
            # A bug in this package rather than a detection miss: something was
            # found and then not replaced. It stops the send either way.
            raise SanitizationFailure(
                reason=f"{label} still contains text that was marked confidential",
                residue=residue,
            )

        unsafe = unsafe_tokens(cleaned)
        if unsafe:
            raise SanitizationFailure(
                reason=(
                    f"{label} still contains "
                    f"{', '.join(unsafe)} after sanitization"
                ),
                residue=unsafe,
            )

        log.info(
            "sanitized %s: %d entities replaced", label, len(replacements)
        )

        return SanitizedText(text=cleaned, replacements=replacements)

    def sanitize_document(
        self,
        document: ReviewDocument,
    ) -> ReviewDocument:
        """Return a sanitized copy of a review document.

        The original document is never modified. All text that can appear in the
        document-analysis prompt is detected together so the local model sees the
        document as one unit and the shared registry assigns consistent
        placeholders.
        """

        # The segments and `content` hold the same words: content is built by
        # joining the segments. Scanning both sent the whole document to the
        # detector twice, doubling the windows and therefore doubling the
        # slowest stage in the review for no extra coverage.
        #
        # The segments win when there are any, because they also carry the
        # spreadsheet values and locators that `content` flattens away.
        scan_parts: list[str] = [document.name]

        if document.parsed.segments:
            for segment in document.parsed.segments:
                scan_parts.append(segment.locator)
                scan_parts.append(segment.text)

                if segment.value is not None:
                    scan_parts.append(segment.value)
        else:
            # A parser that produced no segments still produced text, and that
            # text still has to be scanned.
            scan_parts.append(document.parsed.content)

        # Duplicate lines are common in a document (a repeated header, a
        # boilerplate footer) and each copy costs the detector another pass over
        # the same words. Detection only needs to see a name once; substitution
        # afterwards is a plain string replace over the real text.
        seen: set[str] = set()
        unique_parts: list[str] = []

        for part in scan_parts:
            if not part or not part.strip():
                continue
            key = part.strip()
            if key in seen:
                continue
            seen.add(key)
            unique_parts.append(part)

        scan_text = "\n\n".join(unique_parts)

        scanned = self.sanitize(
            scan_text,
            label=f"document {document.document_id}",
        )

        replacements = dict(scanned.replacements)

        # Include everything already known by the review-wide registry.
        # This matters when an entity was first discovered in another document.
        for key in self._registry.entity_keys:
            placeholder = self._registry.mapping_for(key)

            if placeholder is not None:
                replacements.setdefault(key, placeholder)

        def clean(text: str) -> str:
            return substitute(text, replacements)

        sanitized_segments = [
            replace(
                segment,
                locator=clean(segment.locator),
                text=clean(segment.text),
                value=(
                    clean(segment.value)
                    if segment.value is not None
                    else None
                ),
            )
            for segment in document.parsed.segments
        ]

        sanitized_parsed = replace(
            document.parsed,
            name=clean(document.parsed.name),
            content=clean(document.parsed.content),
            segments=sanitized_segments,
        )

        return replace(
            document,
            parsed=sanitized_parsed,
        )

    def sanitize_many(
        self,
        texts: list[str],
        *,
        label: str = "text",
    ) -> list[str]:
        """Sanitize several short strings as one unit.

        The reviewer sanitizes whole documents; the proposal builder sanitizes
        a ledger of one-line values and a consultant's latest message. Calling
        `sanitize` per string would run the local detector once per value,
        which is the slowest thing in the request multiplied by the size of the
        ledger.

        Detection therefore runs once over everything joined together, and
        substitution runs per string afterwards. That also makes detection
        better rather than only faster: a client named in full in one value and
        by its short form in another is one entity when the detector sees both
        at once.

        Returns a list positionally matching the input. Empty strings pass
        through untouched.
        """
        if not texts:
            return []

        # Deduplicated for the detector only. The same boilerplate line
        # repeated across ten facts costs one look, not ten.
        seen: set[str] = set()
        unique: list[str] = []

        for text in texts:
            key = text.strip()
            if not key or key in seen:
                continue
            seen.add(key)
            unique.append(text)

        if not unique:
            return list(texts)

        scanned = self.sanitize("\n\n".join(unique), label=label)

        replacements = dict(scanned.replacements)

        # Everything the registry already knows, including entities first seen
        # in an earlier document or an earlier turn.
        for key in self._registry.entity_keys:
            placeholder = self._registry.mapping_for(key)
            if placeholder is not None:
                replacements.setdefault(key, placeholder)

        return [substitute(text, replacements) for text in texts]

    def seed(self, entities: list[Entity]) -> None:
        """Register entities that are already known to be confidential.

        Used to make the decision monotonic across a multi-turn conversation.
        Detection is a local model and a model that finds a name once may miss
        it later; seeding what is already known means a literal that has ever
        been confidential stays that way for the rest of the request.
        """
        if entities:
            self._registry.register(entities)

    def restore(self, text: str) -> str:
        """Put the real values back, for text about to be shown to a person."""
        return self._registry.restore(text)

    def _detect(self, text: str) -> list[Entity]:
        mechanical = patterns.detect(text)
        semantic = self._detector.detect(text)

        # Deduplicated by literal, with the deterministic layer winning: if
        # both found the same string, the regex classification is the one that
        # is reproducible.
        merged: dict[str, Entity] = {}

        for entity in semantic:
            merged[entity.key] = entity

        for entity in mechanical:
            merged[entity.key] = entity

        return list(merged.values())
