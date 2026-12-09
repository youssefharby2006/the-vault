from orchestration.state import VaultState
from claude.service import ClaudeService

class PlanNode:
    def __init__(self, claude_service: ClaudeService):
        self._claude_service = claude_service

    async def run(self, state: VaultState) -> dict:
        plan = await self._claude_service.plan(
            question=state["question"],
            history=state.get("history"),
            document=state.get("document"),
        )

        return {
            "contextualized_question": plan.contextualized_question,
            "planned_queries": plan.queries,
            "document_requests": plan.document_requests,
            "document_evidence": plan.document_evidence,
        }