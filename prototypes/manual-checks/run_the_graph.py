import asyncio

from claude.client import ClaudeCLIClient
from claude.parser import ClaudeParser
from claude.process_manager import ClaudeProcessManager
from claude.service import ClaudeService
from embed.qwen_embedder import QwenOllamaEmbedder
from generation.service import GenerationService
from LLM.ollama_server import OllamaServer
from config import GENERATION_MODEL
from orchestration.graph import build_graph
from retrieve.hybrid_retriever import HybridRetriever
from tools.vault_search import VaultSearch
from tools.external_search import ExternalSearch
from orchestration.state import VaultState

async def main():
    manager = ClaudeProcessManager()

    client = ClaudeCLIClient(
        process_manager=manager,
    )

    parser = ClaudeParser()

    claude_service = ClaudeService(
        client=client,
        parser=parser,
    )

    embedder = QwenOllamaEmbedder()

    retriever = HybridRetriever(
        embedder=embedder
    )

    vault_search = VaultSearch(
        retriever=retriever,
    )
    external_search = ExternalSearch()

    generation_service = GenerationService(
        model_server=OllamaServer(model=GENERATION_MODEL),
    )

    graph = build_graph(
        claude_service=claude_service,
        vault_search=vault_search,
        external_search=external_search,
        generation_service=generation_service,
    )

    """result = await graph.ainvoke(
        {
            "question": (
               "Compare how HubSpot default module versioning works with how module versions are specified in themes."
                " also How does HubSpot handle payroll tax calculations for employees??"
                )
        }
    )"""
    state: VaultState = {
    "question": "What about themes?",
    "history": [
        {
            "role": "user",
            "content": "How does HubSpot default module versioning work?"
        },
        {
            "role": "assistant",
            "content": "It controls which version of a default module is used..."
        },
    ],}

    result = await graph.ainvoke(state)

    print("ORIGINAL:")
    print(result["question"])

    print("\nCONTEXTUALIZED:")
    print(result["contextualized_question"])

    print("\nDOCUMENT REQUESTS:")
    print(result["document_requests"])

    print("\nDOCUMENT EVIDENCE:")
    print(result["document_evidence"])

    print("\nQUERIES:")
    for query in result["planned_queries"]:
        print("-", query)


    """print("\nPlanned queries:")

    for query in result["planned_queries"]:
        print(f"- {query}")"""

    print("\nInternal results:")

    for query, chunks in zip(
        result["planned_queries"],
        result["internal_results"],
    ):
        print(f"\n=== {query} ===")

        for chunk in chunks:
            print(f"Source: {chunk.source}")
            print(f"Score: {chunk.score}")
            print(f"Text: {chunk.text[:250]}...")
            print()


    print("\nEvaluations:")
    for evaluation in result["evaluations"]:
        print(evaluation)
    print(result["missing_information"])
   
    print("\nExternal results:")

    for response in result.get("external_results", []):
        print(f"\n=== Search: {response.query} ===")

        for evidence in response.results:
            print(f"\n{evidence.id}: {evidence.title}")
            print(f"URL: {evidence.url}")
            print(f"Text: {evidence.text[:300]}")

    """print("\nMISSING INFORMATION:")
    for item in result.get("missing_information", []):
        print("-", item)"""
    print("\n================ FINAL EVIDENCE ================\n")

    evidence_list = result.get("evidence", [])

    if not evidence_list:
        print("No evidence was collected.")

    for index, evidence in enumerate(evidence_list, start=1):
        print(f"Evidence {index}")
        print("Source:", evidence.source)
        print("Title:", evidence.title)
        print("URL:", evidence.url)
        print("Text:", evidence.text)
        print("-" * 70)

asyncio.run(main())
