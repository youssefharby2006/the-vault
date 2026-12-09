"""Extract clean Markdown and metadata from article HTML."""

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from markdownify import markdownify

from .config import (
    BODY_SELECTOR,
    NOISE_SELECTORS,
    TAG_SELECTOR,
    TITLE_SELECTOR,
    UPDATED_SELECTOR,
)
from .models import Extracted


def extract(html: str, url: str) -> Extracted | None:
    """Convert an article page to clean Markdown. Returns None if it is not an article."""
    soup = BeautifulSoup(html, "lxml")
    body = soup.select_one(BODY_SELECTOR)
    if body is None:
        return None

    tags = [t.get_text(" ", strip=True) for t in body.select(TAG_SELECTOR)]
    tags = [t for t in tags if t]  # the chip element is sometimes present but empty

    for selector in NOISE_SELECTORS:
        for node in body.select(selector):
            node.decompose()

    # Citations must resolve, so site-relative hrefs become absolute.
    for link in body.select("a[href]"):
        link["href"] = urljoin(url, link["href"])

    markdown = markdownify(str(body), heading_style="ATX", strip=["img"])
    markdown = markdown.replace(" ", " ")
    markdown = re.sub(r"[ \t]+\n", "\n", markdown)
    markdown = re.sub(r"\n{3,}", "\n\n", markdown).strip()
    if not markdown:
        return None

    title_node = soup.select_one(TITLE_SELECTOR)
    updated_node = soup.select_one(UPDATED_SELECTOR)
    updated = updated_node.get_text(" ", strip=True) if updated_node else None
    if updated:
        updated = updated.removeprefix("Last updated:").strip()

    return Extracted(
        title=title_node.get_text(" ", strip=True) if title_node else url.rsplit("/", 1)[-1],
        body=markdown,
        last_updated=updated,
        tags=tags,
    )
