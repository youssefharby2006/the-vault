"""Fetch every markdown URL listed in HubSpot's developer docs llms.txt index
and write them, one per line, to data_links/hubspot_dev_links.txt.
"""

import re
from pathlib import Path

import requests

LLMS_TXT_URL = "https://developers.hubspot.com/docs/llms.txt"
OUTPUT_FILE = Path(__file__).resolve().parents[1] / "data_links" / "hubspot_dev_links.txt"

# Entries look like: - [Add telemetry](https://developers.hubspot.com/docs/....md): description
# The .md suffix skips the language-variant site links in the "Optional" section.
URL_PATTERN = re.compile(r"\((https?://[^)]+\.md)\)")


def fetch_links(url: str = LLMS_TXT_URL) -> list[str]:
    response = requests.get(url, timeout=30)
    response.raise_for_status()
    return URL_PATTERN.findall(response.text)


def write_links(links: list[str], path: Path = OUTPUT_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(links) + "\n", encoding="utf-8")


if __name__ == "__main__":
    links = fetch_links()
    write_links(links)
    print(f"Wrote {len(links)} links to {OUTPUT_FILE}")
