import json
import re
from typing import Any
from claude.model import ReviewedExternalEvidence
from claude.model import ClaudePlan, ClaudeEvaluation

# A reply that is one fenced block, with or without a language tag. The
# prompts ask for bare JSON and the model usually complies; when it wraps the
# object in a fence or a sentence instead, the object is still there.
_FENCED = re.compile(r"\A\s*```[A-Za-z0-9_-]*[ \t]*\n(.*?)\n?[ \t]*```\s*\Z", re.DOTALL)


def json_object_text(text: str) -> str:
    """The JSON object inside a reply, unwrapped from a fence or from prose.

    Returns the text unchanged when no object can be located; json.loads then
    reports the real problem.
    """
    stripped = text.strip()
    fenced = _FENCED.match(stripped)
    if fenced:
        stripped = fenced.group(1).strip()
    if stripped.startswith("{"):
        return stripped
    start, end = stripped.find("{"), stripped.rfind("}")
    if start != -1 and end > start:
        return stripped[start:end + 1]
    return stripped


class ClaudeParser:
    def parse_json(self, text: str) -> dict[str, Any]:
        if not text or not text.strip():
            # A CLI that printed nothing (a login notice on stderr, a killed
            # process) reaches here as an empty string. Say so, rather than
            # "Expecting value: line 1 column 1 (char 0)".
            raise ValueError("Claude returned an empty response.")

        try:
            data = json.loads(json_object_text(text))

        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Claude returned invalid JSON: {exc}"
            ) from exc

        if not isinstance(data, dict):
            raise ValueError(
                "Claude response must be a JSON object."
            )

        return data

    def parse_plan(self, text: str) -> ClaudePlan:
        data = self.parse_json(text)

        contextualized_question = data.get("contextualized_question")
        queries = data.get("queries")
        document_requests = data.get("document_requests", [])
        document_evidence = data.get("document_evidence", [])

        if not isinstance(contextualized_question, str):
            raise ValueError(
                "Claude plan must contain a 'contextualized_question' string."
            )

        if not contextualized_question.strip():
            raise ValueError(
                "'contextualized_question' must not be empty."
            )

        if not isinstance(queries, list):
            raise ValueError(
                "Claude plan must contain a 'queries' list."
            )

        if not all(
            isinstance(query, str) and query.strip()
            for query in queries
        ):
            raise ValueError(
                "Every query in the Claude plan must be a non-empty string."
            )

        if not isinstance(document_requests, list):
            raise ValueError(
                "'document_requests' must be a list."
            )

        if not all(
            isinstance(item, str) and item.strip()
            for item in document_requests
        ):
            raise ValueError(
                "Every document request must be a non-empty string."
            )

        if not isinstance(document_evidence, list):
            raise ValueError(
                "'document_evidence' must be a list."
            )

        if not all(
            isinstance(item, str) and item.strip()
            for item in document_evidence
        ):
            raise ValueError(
                "Every document evidence item must be a non-empty string."
            )

        return ClaudePlan(
            contextualized_question=contextualized_question.strip(),
            queries=[
                query.strip()
                for query in queries
            ],
            document_requests=[
                item.strip()
                for item in document_requests
            ],
            document_evidence=[
                item.strip()
                for item in document_evidence
            ],
        )

    def parse_evaluation(self, text: str, query: str, chunk_count: int) -> ClaudeEvaluation:
        data = self.parse_json(text)

        usable_chunk_indices = data.get("usable_chunk_indices")
        missing_information = data.get("missing_information")

        if not isinstance(usable_chunk_indices, list):
            raise ValueError(
                "Claude evaluation must contain a 'usable_chunk_indices' list."
            )

        if not all(
            isinstance(index, int) and not isinstance(index, bool)
            for index in usable_chunk_indices
        ):
            raise ValueError(
                "Every usable chunk index must be an integer."
            )

        if len(set(usable_chunk_indices)) != len(usable_chunk_indices):
            raise ValueError(
                "Usable chunk indices must not contain duplicates."
            )

        if not all(
            0 <= index < chunk_count
            for index in usable_chunk_indices
        ):
            raise ValueError(
                "Claude returned a usable chunk index outside the retrieved chunk range."
            )

        if not isinstance(missing_information, list):
            raise ValueError(
                "Claude evaluation must contain a 'missing_information' list."
            )
        if not all(
                isinstance(item, str) and item.strip()
                for item in missing_information
            ):
                raise ValueError(
                    "Every missing information item must be a non-empty string."
                )

        return ClaudeEvaluation(
            query=query,
            usable_chunk_indices=usable_chunk_indices,
            missing_information=[
                item.strip()
                for item in missing_information
            ],
        )

    def parse_external_review(self, text: str) -> list[ReviewedExternalEvidence]:
        # Through parse_json like the plan and the evaluation, so a fenced or
        # prose-wrapped object is read, and a bad one is a ValueError the
        # service's retry catches, rather than a JSONDecodeError that escaped
        # the graph as a 500 (seen on the VM, 2026-09-15).
        data = self.parse_json(text)

        evidence = data.get("evidence")

        if not isinstance(evidence, list):
            raise ValueError("External review must contain an evidence list.")

        reviewed = []

        for item in evidence:
            if not isinstance(item, dict):
                raise ValueError("Each evidence item must be an object.")

            url = item.get("url")
            relevant_evidence = item.get("relevant_evidence")
            title = item.get("title")

            if not isinstance(url, str):
                raise ValueError("Evidence url must be a string.")

            if not isinstance(relevant_evidence, str):
                raise ValueError(
                    "Evidence relevant_evidence must be a string."
                )

            if not isinstance(title, str):
                raise ValueError("Evidence title must be a string.")

            reviewed.append(
                ReviewedExternalEvidence(
                    url=url,
                    title=title,
                    relevant_evidence=relevant_evidence,
                )
            )

        return reviewed