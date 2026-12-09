"""Write one answer per question from what the attachments said.

AnswerPerQueryNode with three attachment-specific choices: the citation carries
the reference's own title, looked up by its link, rather than the label the
reader put on the evidence; a question that found nothing says how many files
were read so silence is never mistaken for an empty file; and the answer ends
with what could not be read, so a failure is on the page rather than in a log.
"""

from __future__ import annotations

from attachments import config as attachments_config
from generation.service import GenerationService
from LLM.model import Evidence
from orchestration.nodes.answer_per_query import AnswerPerQueryNode
from orchestration.nodes.local_answer import LOCAL_RULES
from orchestration.nodes.final_stream import INSUFFICIENT_EVIDENCE_ANSWER
from orchestration.state import VaultState


class AnswerFromAttachmentsNode(AnswerPerQueryNode):
    not_configured = "Attachment answering is not configured on this deployment."

    def __init__(self, generation_service: GenerationService | None):
        super().__init__(generation_service, max_tokens=attachments_config.ANSWER_MAX_TOKENS)

    def title_for(self, state: VaultState, item: Evidence) -> str:
        titles = {
            reference.get("url"): reference.get("title") or reference.get("url")
            for reference in state.get("attachments", [])
            if isinstance(reference, dict) and reference.get("url")
        }
        return titles.get(item.url) or item.title

    def empty_answer(self, state: VaultState, position: int) -> str:
        read = int(state.get("attachments_read", 0) or 0)
        if read:
            return (
                f"Read {read} attachment{'s' if read != 1 else ''} and found nothing "
                "in them that answers this question."
            )
        return INSUFFICIENT_EVIDENCE_ANSWER

    def rules_for(self, state: VaultState) -> str | None:
        return LOCAL_RULES.format(where="the files that were opened")

    def footer(self, state: VaultState) -> str:
        return _footer(
            state.get("attachment_failures", []),
            state.get("attachment_partials", []),
            state.get("attachment_unread_windows", []),
        )


def _footer(
    failures: list[dict], partials: list[dict] | None = None, unread: list[dict] | None = None
) -> str:
    lines: list[str] = []
    if partials:
        lines += ["", "", "Read in part:"]
        for item in partials:
            label = item.get("label") or item.get("url") or "an attachment"
            lines.append(
                f"- {label}: the first {int(item.get('read_chars', 0)):,} of "
                f"{int(item.get('total_chars', 0)):,} characters; the rest was not read "
                f"({item.get('url', '')})"
            )
    if unread:
        lines += ["", "", "Read with gaps:"]
        for item in unread:
            label = item.get("label") or item.get("url") or "an attachment"
            lines.append(
                f"- {label}: {int(item.get('unread', 0))} of {int(item.get('windows', 0))} "
                f"part(s) could not be read for question {item.get('question')}, so the "
                f"answer from it may be incomplete ({item.get('url', '')})"
            )
    if failures:
        lines += ["", "", "Not read:"]
        for item in failures:
            label = item.get("label") or item.get("url") or "an attachment"
            lines.append(f"- {label}: {item.get('reason', 'unknown reason')} ({item.get('url', '')})")
    return "\n".join(lines)
