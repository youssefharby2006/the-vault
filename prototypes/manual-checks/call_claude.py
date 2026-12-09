"""import asyncio
from claude.models import ClaudeRequest
from claude.process_manager import ClaudeProcessManager
from claude.client import ClaudeCLIClient
from claude.parser import ClaudeParser
from claude.service import ClaudeService

async def main():
    manager = ClaudeProcessManager()
    client = ClaudeCLIClient(manager)
    parser = ClaudeParser()
    service = ClaudeService(client, parser)

    plan = await service.plan( "Compare our onboarding process with our lead qualification process.")

    print(plan)
    print(plan.queries)

asyncio.run(main())"""
"""import asyncio
import time

from claude.client import ClaudeCLIClient
from claude.model import ClaudeRequest
from claude.process_manager import ClaudeProcessManager


async def run_request(
    client: ClaudeCLIClient,
    name: str,
) -> None:
    start = time.perf_counter()

    print(f"{name} waiting...")

    response = await client.run(
        ClaudeRequest(
            prompt=f"Reply with exactly: {name}",
            task_type="test",
        )
    )

    duration = time.perf_counter() - start

    print(
        f"{name} finished | "
        f"success={response.success} | "
        f"text={response.text} | "
        f"time={duration:.2f}s"
    )


async def main():
    manager = ClaudeProcessManager(max_concurrency=1)
    client = ClaudeCLIClient(manager)

    await asyncio.gather(
        run_request(client, "REQUEST_A"),
        run_request(client, "REQUEST_B"),
        run_request(client, "REQUEST_C"),
    )


asyncio.run(main())"""
""""
import asyncio
import time

from embed.qwen_embedder import QwenOllamaEmbedder
from retrieve.hybrid_retriever import HybridRetriever
from tools.model import VaultSearchRequest
from tools.vault_search import VaultSearch


async def run_search(
    vault_search: VaultSearch,
    query: str,
):
    start = time.perf_counter()

    results = await vault_search.run(
        VaultSearchRequest(
            query=query,
            top_k=3,
        )
    )

    duration = time.perf_counter() - start

    print(f"\nQuery: {query}")
    print(f"Time: {duration:.2f}s")
    print(f"Results: {len(results)}")

    for result in results:
        print(f"- {result.source}")
        print(f"  Score: {result.score}")

    return results


async def main():
    embedder = QwenOllamaEmbedder()

    retriever = HybridRetriever(
        chunks_path="src/data/embedded_chunks_test.json",
        embedder=embedder,
    )

    vault_search = VaultSearch(retriever)

    total_start = time.perf_counter()

    await asyncio.gather(
        run_search(
            vault_search,
            "How does HubSpot default module versioning work?",
        ),
        run_search(
            vault_search,
            "How are module versions specified in HubSpot themes?",
        ),
    )

    total_duration = time.perf_counter() - total_start

    print(f"\nTotal time: {total_duration:.2f}s")


asyncio.run(main())
"""
import asyncio

from claude.client import ClaudeCLIClient
from claude.parser import ClaudeParser
from claude.process_manager import ClaudeProcessManager
from claude.service import ClaudeService
from embed.qwen_embedder import QwenOllamaEmbedder
from retrieve.hybrid_retriever import HybridRetriever
from tools.model import VaultSearchRequest
from tools.vault_search import VaultSearch


async def main():
    # Claude setup
    manager = ClaudeProcessManager(max_concurrency=1)
    client = ClaudeCLIClient(manager)
    parser = ClaudeParser()

    claude_service = ClaudeService(
        client=client,
        parser=parser,
    )

    # Retrieval setup
    embedder = QwenOllamaEmbedder()

    retriever = HybridRetriever(
        chunks_path="src/data/embedded_chunks_test.json",
        embedder=embedder,
    )

    vault_search = VaultSearch(
        retriever=retriever,
    )

    # 1. Claude decomposes the question
    plan = await claude_service.plan(
        "Compare how HubSpot default module versioning works "
        "with how module versions are specified in themes."
    )

    print("Claude planned queries:")

    for query in plan.queries:
        print(f"- {query}")

    # 2. Turn each planned query into an internal search
    search_tasks = [
        vault_search.run(
            VaultSearchRequest(
                query=query,
                top_k=3,
            )
        )
        for query in plan.queries
    ]

    # 3. Run all internal searches concurrently
    all_results = await asyncio.gather(
        *search_tasks
    )

    # 4. Print results grouped by query
    for query, results in zip(
        plan.queries,
        all_results,
    ):
        print(f"\n=== Query: {query} ===")

        for result in results:
            print(f"Source: {result.source}")
            print(f"Score: {result.score}")
            print(f"Text: {result.text[:300]}...")
            print()


asyncio.run(main())