"""Everything the attachment route needs, built once at startup."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from attachments.fetch import Opener
from attachments.local_reader import LocalReader
from generation.service import GenerationService


@dataclass
class AttachmentRoute:
    opener: Opener
    # Both MUST be local. An opened attachment is client material and is read
    # and answered on this machine only.
    reader: LocalReader
    generation_service: GenerationService
    # The reference table, for recording that a reference was opened.
    store: Any
