"""Download a HubSpot developer markdown page to the local data directory."""

from pathlib import Path
from urllib.parse import unquote, urlparse

import requests


OUTPUT_DIR = Path(__file__).resolve().parents[2] / "data" / "hubspot_developer_docs"


def _output_filename(link: str) -> str:
    parsed = urlparse(link)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid HubSpot developer docs URL: {link!r}")

    path = unquote(parsed.path).strip("/")
    if path.startswith("docs/"):
        path = path.removeprefix("docs/")
    if path.endswith(".md"):
        path = path[:-3]

    parts = [part for part in path.split("/") if part not in {"", ".", ".."}]
    if not parts:
        raise ValueError(f"URL does not contain a document name: {link!r}")

    # Including the complete docs path avoids collisions between common names
    # such as the many `overview.md` pages in HubSpot's index.
    return "__".join(parts) + ".txt"


def fetch_hubspot_dev_markdown(link, output_dir: Path = OUTPUT_DIR) -> Path:
    response = requests.get(link, timeout=30)
    response.raise_for_status()

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / _output_filename(link)
    output_path.write_text(response.text, encoding="utf-8")
    return output_path

if __name__ == "__main__":
    link = "https://developers.hubspot.com/docs/apps/developer-platform/add-features/ui-extensions/ui-components/app-page-components/page-title.md"
    new_path = fetch_hubspot_dev_markdown(link=link)

    print(f"Markdown fetched and created successfully at {new_path}")
