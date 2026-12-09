from orchestration.state import VaultState


class CollectMissingNode:
    async def run(self, state: VaultState) -> dict[str, list[str]]:
        missing_information = list(dict.fromkeys(
            item
            for evaluation in state.get("evaluations", [])
            for item in evaluation.missing_information
        ))

        return {
            "missing_information": missing_information
        }