from generation.service import GenerationService
from retrieve.hybrid_retriever import HybridRetriever
from LLM.ollama_server import OllamaServer
from rag_service import RAGService
from config import GENERATION_MODEL

model_server = OllamaServer(model=GENERATION_MODEL)
generation_service = GenerationService(model_server)

retriever = HybridRetriever()
rag_service = RAGService(retriever, generation_service)


question = "How does default module versioning work?"

results = retriever.retrieve(
    query=question,
    top_k=5,
)

for result in results:
    print("\n" + "=" * 70)
    print("ID:", result.id)
    print("Source:", result.source)
    print("Score:", result.score)
    print("Text:", result.text[:500])

print("\n\nFINAL ANSWER:\n")


for piece in rag_service.stream_answer(question):
    print(piece, end="", flush=True)
