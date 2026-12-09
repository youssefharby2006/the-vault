from claude.interface import ClaudeClient
from claude.prompts import build_planner_prompt, build_evaluation_prompt
from claude.parser import ClaudeParser
from claude.model import ClaudeRequest, ClaudePlan, ClaudeEvaluation
from config import CLAUDE_TIMEOUT_SECONDS
from claude.model import ReviewedExternalEvidence
from claude.prompts import build_external_review_prompt
from tools.model import ExternalSearchResponse
from retrieve.model import RetrievedChunk
from orchestration.state import HistoryMessage
from documents.model import ParsedDocument

class ClaudeService:

    def __init__(self, client: ClaudeClient, parser: ClaudeParser):
        self._client = client
        self._parser = parser

    async def plan(
        self,
        question: str,
        history: list[HistoryMessage] | None = None,
        document: ParsedDocument | None = None,
    ) -> ClaudePlan:
        prompt = build_planner_prompt(
            question=question,
            history=history or [],
            document=document,
        )

        request = ClaudeRequest(
            prompt,
            "planner",
            CLAUDE_TIMEOUT_SECONDS,
        )

        for attempt in range(2):
            response = await self._client.run(request)

            if not response.success:
                raise RuntimeError(
                    response.error or "Claude planner failed."
                )

            try:
                return self._parser.parse_plan(response.text)

            except ValueError:
                if attempt == 1:
                    raise

        raise RuntimeError(
            "Claude planner retry loop exited unexpectedly."
        )

    async def evaluate(self, contextualized_question: str, query: str, chunks: list[RetrievedChunk]) -> ClaudeEvaluation:

            if chunks:
                chunks_text = "\n\n".join(
                (
                    f"[CHUNK {index}]\n"
                    f"Text:\n{chunk.text}"
                )
                for index, chunk in enumerate(chunks)
                )
            else:
                chunks_text = "No relevant internal evidence was retrieved."

            prompt = build_evaluation_prompt(contextualized_question, query, chunks_text)

            request = ClaudeRequest(prompt, "evaluation", CLAUDE_TIMEOUT_SECONDS)

            for attempt in range(2):
                    response = await self._client.run(request)

                    if not response.success:
                        raise RuntimeError(
                            response.error or "Claude evaluation failed."
                        )

                    try:
                        return self._parser.parse_evaluation(text=response.text, query=query, chunk_count=len(chunks))

                    except ValueError:
                        if attempt == 1:
                            raise

            raise RuntimeError("Claude evaluation retry loop exited unexpectedly.")

    async def review_external_evidence(
        self,
        question: str,
        missing_information: list[str],
        external_results: list[ExternalSearchResponse],
    ) -> list[ReviewedExternalEvidence]:

        prompt = build_external_review_prompt(
            question=question,
            missing_information=missing_information,
            external_results=external_results,
        )

        request = ClaudeRequest(
            prompt,
            "external_review",
            CLAUDE_TIMEOUT_SECONDS,
        )

        for attempt in range(2):
            response = await self._client.run(request)

            if not response.success:
                raise RuntimeError(
                    response.error or "Claude external review failed."
                )

            try:
                return self._parser.parse_external_review(
                    text=response.text
                )

            except ValueError:
                if attempt == 1:
                    raise

        raise RuntimeError(
            "Claude external review retry loop exited unexpectedly."
        )