import re
import json
from pathlib import Path

SOURCE_URLS_FILE = Path(__file__).resolve().parent.parent / "md_files" / "source_urls.json"

_url_cache: dict[str, str] | None = None


def _load_source_urls() -> dict[str, str]:
    global _url_cache
    if _url_cache is None:
        if SOURCE_URLS_FILE.exists():
            _url_cache = json.loads(SOURCE_URLS_FILE.read_text(encoding="utf-8"))
        else:
            _url_cache = {}
    return _url_cache


def _front_matter_url(local_path: str) -> str | None:
    """Read source_url from the front matter scrape.py wrote onto the page."""
    page = Path(local_path)
    if not page.exists():
        return None

    for line in page.read_text(encoding="utf-8").splitlines()[:10]:
        if line.startswith("source_url:"):
            return line.split(":", 1)[1].strip()
    return None


def _resolve_source_url(local_path: str) -> str:
    """Map a local md file path to its original URL."""
    filename = Path(local_path).name
    urls = _load_source_urls()
    if filename in urls:
        return urls[filename]

    url = _front_matter_url(local_path)
    if url is None:
        print(f"Warning: no source URL for {filename}, citations will hold a local path")
        return local_path
    return url


def parse_chunk_file(filepath, collection="default", manifest_path=None):
    with open(filepath, "r", encoding="utf-8") as f:
        content = f.read()

    if manifest_path is None:
        manifest_path = filepath

    chunk_blocks = re.split(r"-{10,}\nCHUNK \d+ OF \d+\n", content)[1:]
    chunks = []

    for i, block in enumerate(chunk_blocks):
        id_match = re.search(r"ID: (\S+)", block)
        token_match = re.search(r"Tokens: (\d+)", block)
        meta_match = re.search(r"Metadata: (\{.*\})", block)
        parts = re.split(r"-{10,}\n", block, maxsplit=1)

        if len(parts) < 2 or not meta_match:
            print(f"Warning: chunk {i} malformed, skipping")
            continue

        text = parts[1].strip()
        auto_meta = json.loads(meta_match.group(1))

        header_path = auto_meta.get("headerPath", [])
        local_path = auto_meta.get("sourcePath", filepath)
        source_name = Path(local_path).stem
        source_url = _resolve_source_url(local_path)

        has_code = "```" in text
        has_table = "|" in text and re.search(r"^\|.+\|$", text, re.MULTILINE)

        chunk = {
            "collection": collection,
            "chunk_id": id_match.group(1) if id_match else f"{source_name}_{i}",
            "manifest_path": manifest_path,
            "source_path": source_url,
            "source_name": source_name,
            "chunk_index": auto_meta.get("chunkIndex", i),
            "token_count": int(token_match.group(1)) if token_match else 0,
            "header_path": header_path,
            "header_text": " > ".join(header_path),
            "content": text,
            "metadata": {
                "header_depth": auto_meta.get("headerDepth", 0),
                "section_index": auto_meta.get("sectionIndex", 0),
                "chunk_in_section": auto_meta.get("chunkInSection", 0),
                "content_type": auto_meta.get("contentType", "markdown"),
                "chunk_kind": "code" if has_code else "prose",
                "has_table": bool(has_table),
            },
        }

        chunks.append(chunk)

    return chunks
