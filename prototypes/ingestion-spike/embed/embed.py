import json
import requests
from parser import parse_chunk_file
from pathlib import Path

script_dir = Path(__file__).resolve().parent
chunked_dir = script_dir.parent / "auto-chunker" / "test_chunked_output"
output_dir = script_dir.parent / "test_embedded_data"

EMBEDDING_MODEL = "qwen3-embedding:4b"
OLLAMA_HOST = "http://localhost:11434"


def embed_text(text, model=EMBEDDING_MODEL, host=OLLAMA_HOST):
    response = requests.post(
        f"{host}/api/embeddings",
        json={"model": model, "prompt": text}
    )
    response.raise_for_status()
    return response.json()["embedding"]


if __name__ == "__main__":
    output_dir.mkdir(parents=True, exist_ok=True)

    for txt_file in sorted(chunked_dir.glob("*.txt")):
        chunks = parse_chunk_file(txt_file, "hubspot_knowledge_base_docs")
        content = txt_file.read_text(encoding="utf-8")

        print(f"Parsed {len(chunks)} chunks\n")

        for i, chunk in enumerate(chunks, start=1):
            chunk["embedding"] = embed_text(chunk["content"])
            chunk["embedding_model"] = EMBEDDING_MODEL
            dim = len(chunk["embedding"])
            print(f"  [{i}/{len(chunks)}] {chunk['header_text']} ({chunk['token_count']} tokens, {dim}d)")

        output_path = output_dir / f"{txt_file.stem}_embedded.json"
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(chunks, f, indent=2, ensure_ascii=False, default=str)

        print(f"\nSaved to {output_path}")
