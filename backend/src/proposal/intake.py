"""Turn an uploaded brief into documents the builder can read from.

Almost entirely a reuse seam. Expanding archives, parsing PDF, DOCX, XLSX, CSV
and TXT into addressable segments, deriving a stable document id and holding
the safety limits is all already solved by `review.intake.collect_documents`,
and none of it is different because the document is an RFP rather than a
proposal under review.

This module exists for the one place where the builder genuinely differs:
**an empty upload is legitimate here.** "Build from scratch" is one of the two
ways into the wizard, and the reviewer's intake correctly refuses a request
with no files because a review of nothing is a contradiction. A proposal
started from nothing is not.

Known debt, deliberately not paid here: `collect_documents` and
`ReviewDocument` are general document-intake concepts that happen to live under
`review/`. Moving them to `documents/` would be the right shape, and it is a
refactor rather than part of this feature. See CLAUDE.md on keeping refactors
surgical and separate.
"""

from __future__ import annotations

import logging
import time

from review.intake import IntakeError, collect_documents
from review.model import DocumentFailure, ReviewDocument
from timing import elapsed_ms, log_timing

log = logging.getLogger(__name__)

__all__ = ["IntakeError", "collect_brief"]


def collect_brief(
    uploads: list[tuple[str, bytes]],
) -> tuple[list[ReviewDocument], list[DocumentFailure]]:
    """Parse an uploaded brief, RFP or SOW. Nothing uploaded is not an error.

    Returns the documents that parsed and the failures that did not, with the
    same policy the reviewer uses: one unreadable file is a fact about that
    file, and a breach of a request-level safety limit raises IntakeError
    because the request itself is not safe to process.
    """
    if not uploads:
        # The whole point of the "build from scratch" path. Logged so the two
        # entry routes are distinguishable in a trace.
        log_timing(
            "proposal_intake",
            uploads=0,
            documents=0,
            failed=0,
            total_ms=0,
            status="from_scratch",
        )
        return [], []

    started = time.perf_counter()
    documents, failures = collect_documents(uploads)

    log_timing(
        "proposal_intake",
        uploads=len(uploads),
        documents=len(documents),
        failed=len(failures),
        bytes=sum(len(data) for _, data in uploads),
        total_ms=elapsed_ms(started),
        status="ok",
    )

    return documents, failures
