from collections.abc import Iterator
from retrieve.hybrid_retriever import HybridRetriever
from retrieve.model import RetrievedChunk
from generation.service import GenerationService
from LLM.model import Evidence, Message, GenerationResponse


def to_internal_evidence(chunks: list[RetrievedChunk]) -> list[Evidence]:
    return [
        Evidence(
            source="internal",
            # The document's name, falling back to its address only when the
            # chunker recorded none. A citation that reads as a URL with a
            # UUID in it is not a citation a consultant can check.
            title=chunk.title or chunk.source,
            url=chunk.source,
            text=chunk.text,
        )
        for chunk in chunks
    ]

class RAGService:
    def __init__(self, retriever: HybridRetriever, generation_service: GenerationService):
        self.retriever = retriever
        self.generation_service = generation_service

    def answer(
            self,
            question: str,
            history: list[Message] | None = None,
            top_k: int = 5
    ) -> GenerationResponse:
        chunks = self.retriever.retrieve(question, top_k)
        evidence = to_internal_evidence(chunks)

        return self.generation_service.answer(question, evidence, history)
    
    def stream_answer(
            self,
            question: str,
            history: list[Message] | None = None,
            top_k: int = 5   
    ) -> Iterator[str]:
        chunks = self.retriever.retrieve(question, top_k)
        evidence = to_internal_evidence(chunks)

        yield from self.generation_service.stream_answer(question, evidence, history)
