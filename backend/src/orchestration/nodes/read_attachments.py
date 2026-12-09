"""Open and read every reference the command resolved to, on this machine.

Sequential on purpose. Each attachment is one or more local model calls per
question, slow on this hardware, and the person is watching a stage line:
one attachment at a time gives them a true count.

Several questions share the expensive half. A reference is opened once; the
local reader is then asked each question against the same text, and the
evidence is kept per question so each gets its own answer.

Every failure is recorded against the reference and the rest continue. The
answer names what could not be read, so a missing file is never mistaken for a
file that had nothing to say.
"""

from __future__ import annotations

import asyncio
import logging

from attachments.fetch import CannotOpen
from attachments.model import PROVIDER_LABELS, OpenFailure, Reference
from attachments.route import AttachmentRoute
from LLM.model import Evidence
from orchestration.nodes.answer_per_query import _stream_writer
from orchestration.state import VaultState, queries_of

log = logging.getLogger(__name__)


class ReadAttachmentsNode:
    def __init__(self, route: AttachmentRoute | None):
        self._route = route

    async def run(self, state: VaultState) -> dict:
        references = [Reference.from_state(item) for item in state.get("attachments", [])]
        queries = queries_of(state)
        refusals = state.get("refusals") or {}
        writer = _stream_writer()

        def stage(name: str, message: str) -> None:
            writer({"event": "stage", "data": {"stage": name, "message": message}})

        def refused(reason: str) -> dict:
            return {
                "evidence": [],
                "evidence_by_query": [[] for _ in queries],
                "attachment_failures": [
                    OpenFailure(item.reference_id, item.label, item.url, reason).as_state()
                    for item in references
                ],
                "attachment_partials": [],
                "attachment_unread_windows": [],
                "attachments_read": 0,
            }

        if self._route is None:
            return refused("attachment reading is switched off on this deployment")

        if all(query in refusals for query in queries):
            # Every question is answered by its refusal. Opening the files
            # would download and parse them for nothing, and a file nobody
            # read for is not a failure either.
            return {
                "evidence": [],
                "evidence_by_query": [[] for _ in queries],
                "attachment_failures": [],
                "attachment_partials": [],
                "attachment_unread_windows": [],
                "attachments_read": 0,
            }

        evidence_by_query: list[list[Evidence]] = [[] for _ in queries]
        failures: list[OpenFailure] = []
        partials: list[dict] = []
        unread: list[dict] = []
        read = 0
        total = len(references)

        for index, reference in enumerate(references, start=1):
            label = reference.label

            def fail(reason: str, status: str | None = None) -> None:
                failures.append(
                    OpenFailure(reference.reference_id, label, reference.url, reason)
                )
                self._route.store.mark_opened(
                    reference.reference_id, status or f"failed: {reason}"[:200]
                )

            if not reference.readable:
                kind = PROVIDER_LABELS.get(reference.provider, "this kind of link")
                fail(f"{kind} cannot be read as text; open it directly", status="unreadable kind")
                continue

            stage("reading", f"Opening attachment {index} of {total}: {label}")
            try:
                parsed = await asyncio.to_thread(self._route.opener.open, reference)
            except CannotOpen as err:
                fail(str(err))
                continue
            except Exception as err:
                log.exception("opening %s failed", reference.reference_id)
                fail(f"could not be fetched ({type(err).__name__})")
                continue

            # Cut to the reading ceiling by the opener. Said in the stage line
            # now and in the answer later, so a partial read is never taken
            # for a whole one.
            truncated_from = (
                parsed.metadata.get("truncated_from") if isinstance(parsed.metadata, dict) else None
            )
            if truncated_from:
                partials.append({
                    "reference_id": reference.reference_id,
                    "label": label,
                    "url": reference.url,
                    "read_chars": len(parsed.content),
                    "total_chars": int(truncated_from),
                })
            size_note = (
                f"the first {len(parsed.content):,} of {int(truncated_from):,} characters"
                if truncated_from
                else f"{len(parsed.content):,} characters"
            )

            answered_any = False
            added = 0
            for position, query in enumerate(queries):
                if query in refusals:
                    # Answered with its refusal; reading for it would cost a
                    # full pass over the file for nothing.
                    continue
                stage(
                    "reading",
                    f"Reading {label} ({index} of {total})"
                    + (f" for question {position + 1} of {len(queries)}" if len(queries) > 1 else "")
                    + f", {size_note}",
                )
                try:
                    result = await asyncio.to_thread(self._route.reader.read, parsed, query)
                except Exception as err:
                    log.exception("reading %s for question %d failed", reference.reference_id, position + 1)
                    fail(
                        f"the reader failed for question {position + 1} ({type(err).__name__})",
                        status=f"failed: reader, question {position + 1}",
                    )
                    continue

                if result.windows and result.unreadable_windows == result.windows:
                    fail(
                        f"the reader returned nothing usable for question {position + 1}",
                        status=f"failed: reader, question {position + 1}",
                    )
                    continue

                if result.unreadable_windows:
                    # Some windows failed and the rest were read. Said in the
                    # answer, so "found nothing" is never claimed about text
                    # the reader could not see.
                    unread.append({
                        "reference_id": reference.reference_id,
                        "label": label,
                        "url": reference.url,
                        "question": position + 1,
                        "unread": result.unreadable_windows,
                        "windows": result.windows,
                    })

                answered_any = True
                added += len(result.passages)
                for passage in result.passages:
                    evidence_by_query[position].append(
                        Evidence(source="internal", title=label, url=reference.url, text=passage)
                    )

            if answered_any:
                read += 1
                self._route.store.mark_opened(reference.reference_id, "ok")
                log.info(
                    "read attachment %s: %d passage(s) over %d question(s) from %d characters",
                    reference.reference_id,
                    added,
                    len(queries),
                    len(parsed.content),
                )

        return {
            "evidence": [item for group in evidence_by_query for item in group],
            "evidence_by_query": evidence_by_query,
            "attachment_failures": [item.as_state() for item in failures],
            "attachment_partials": partials,
            "attachment_unread_windows": unread,
            "attachments_read": read,
        }
