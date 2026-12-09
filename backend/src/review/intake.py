"""Turn what was uploaded into documents the reviewer can work on.

Three jobs, in order: expand archives, parse each file, and give every result a
stable identity. Everything above this point deals in `ReviewDocument` and
never in bytes or filenames.

Two kinds of failure, kept apart on purpose:

  * A file that cannot be read is recorded as a DocumentFailure and the review
    continues without it. One corrupt PDF in a set of ten is a fact about that
    PDF.
  * A breach of a request-level safety limit raises IntakeError, because the
    request itself is not safe to process and continuing would mean deciding
    on the caller's behalf which of their files to ignore.
"""

from __future__ import annotations

import hashlib
import logging
import time

from config import (
    REVIEW_MAX_FILE_BYTES,
    REVIEW_MAX_FILES,
    REVIEW_MAX_TOTAL_BYTES,
)
from documents.archive import ArchiveError, expand_archive, is_archive
from documents.parser import DocumentParser
from timing import elapsed_ms, log_timing
from review.model import DocumentFailure, DocumentProvenance, ReviewDocument

log = logging.getLogger(__name__)

# Enough of the digest to keep documents apart in one review while staying
# short enough to read in a log line or a citation.
DOCUMENT_ID_LENGTH = 12


class IntakeError(Exception):
    """The request cannot be processed. The message is displayable."""


def document_id_for(source_path: str, data: bytes) -> str:
    """A stable id for one document.

    Derived from the content and the address it arrived at, never from arrival
    order, so the same upload set always produces the same ids and a finding
    recorded against one can be resolved later. Two identical files that came
    by different routes keep different ids, because their provenance differs
    and a reader needs to know which one a finding refers to.
    """
    digest = hashlib.sha256()
    digest.update(source_path.encode("utf-8"))
    digest.update(b"\0")
    digest.update(data)
    return f"doc_{digest.hexdigest()[:DOCUMENT_ID_LENGTH]}"


def collect_documents(
    uploads: list[tuple[str, bytes]],
    parser: DocumentParser | None = None,
) -> tuple[list[ReviewDocument], list[DocumentFailure]]:
    """Expand, parse and identify everything that was uploaded.

    Returns the documents that parsed and the failures that did not. Raises
    IntakeError only when the request as a whole is unusable.
    """
    parser = parser or DocumentParser()

    # Expansion and parsing happen before the graph starts and before any model
    # is involved, so they are invisible in the stage timings unless measured
    # here. A ZIP of scanned PDFs spends real time in this function.
    started = time.perf_counter()

    if not uploads:
        raise IntakeError("At least one file is required.")

    total_uploaded = sum(len(data) for _, data in uploads)
    if total_uploaded > REVIEW_MAX_TOTAL_BYTES:
        raise IntakeError(
            f"The upload is {total_uploaded} bytes, more than the "
            f"{REVIEW_MAX_TOTAL_BYTES} allowed."
        )

    candidates, failures = _expand(uploads)

    if len(candidates) > REVIEW_MAX_FILES:
        raise IntakeError(
            f"The upload contains {len(candidates)} files, more than the "
            f"{REVIEW_MAX_FILES} allowed."
        )

    documents: list[ReviewDocument] = []
    seen: set[str] = set()

    for name, data, provenance in candidates:
        if len(data) > REVIEW_MAX_FILE_BYTES:
            failures.append(
                DocumentFailure(
                    name=name,
                    stage="intake",
                    error=(
                        f"File is {len(data)} bytes, more than the "
                        f"{REVIEW_MAX_FILE_BYTES} allowed."
                    ),
                    provenance=provenance,
                )
            )
            continue

        identifier = document_id_for(provenance.source_path or name, data)

        # The same bytes at the same address twice is one document. It happens
        # when a file is uploaded directly and again inside an archive listed
        # under the same path, and analysing it twice would double its findings.
        if identifier in seen:
            # The id, never the filename: intake runs before the registry exists,
            # so a name carrying the client cannot be pseudonymised yet.
            log.info("skipping duplicate document %s", identifier)
            continue

        try:
            parsed = parser.parse(name, data)
        except ValueError as err:
            failures.append(
                DocumentFailure(
                    name=name,
                    stage="parse",
                    error=str(err),
                    document_id=identifier,
                    provenance=provenance,
                )
            )
            continue
        except Exception as err:
            # A parser fed a corrupt file of a supported type. Reported the
            # same way as an unsupported one: this file is out, the rest run.
            log.exception("failed to parse document %s", identifier)
            failures.append(
                DocumentFailure(
                    name=name,
                    stage="parse",
                    error=f"The file could not be read: {err}",
                    document_id=identifier,
                    provenance=provenance,
                )
            )
            continue

        if not parsed.content.strip():
            failures.append(
                DocumentFailure(
                    name=name,
                    stage="parse",
                    error="No readable text was found in this file.",
                    document_id=identifier,
                    provenance=provenance,
                )
            )
            continue

        seen.add(identifier)
        documents.append(
            ReviewDocument(
                document_id=identifier,
                provenance=provenance,
                parsed=parsed,
            )
        )

    log_timing(
        "intake",
        uploads=len(uploads),
        expanded=len(candidates),
        documents=len(documents),
        failed=len(failures),
        bytes=total_uploaded,
        total_ms=elapsed_ms(started),
        status="ok" if documents else "empty",
    )

    if not documents:
        raise IntakeError(
            "None of the uploaded files could be read as a document."
        )

    return documents, failures


def _expand(
    uploads: list[tuple[str, bytes]],
) -> tuple[list[tuple[str, bytes, DocumentProvenance]], list[DocumentFailure]]:
    """Replace each archive with its members, leaving other files alone."""
    candidates: list[tuple[str, bytes, DocumentProvenance]] = []
    failures: list[DocumentFailure] = []

    for name, data in uploads:
        if not is_archive(name):
            candidates.append(
                (name, data, DocumentProvenance(origin="upload", internal_path=name))
            )
            continue

        try:
            members = expand_archive(name, data)
        except ArchiveError as err:
            # The archive is the unit that failed, so it is one failure rather
            # than one per file nobody can see.
            failures.append(
                DocumentFailure(name=name, stage="archive", error=str(err))
            )
            continue

        if not members:
            failures.append(
                DocumentFailure(
                    name=name,
                    stage="archive",
                    error="The archive contains no files.",
                )
            )
            continue

        for member in members:
            candidates.append(
                (
                    member.name,
                    member.data,
                    DocumentProvenance(
                        origin="archive",
                        archive_name=member.archive_name,
                        internal_path=member.internal_path,
                    ),
                )
            )

    return candidates, failures
