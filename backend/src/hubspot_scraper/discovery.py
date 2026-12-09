"""Discover candidate articles from topic pages and the sitemap."""

import asyncio
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .config import (
    ARTICLE_LINK_SELECTOR,
    BASE_URL,
    LOCALES,
    SITEMAP_URL,
    TOPIC_LINKS_FILE,
    TOPIC_SECTION_SELECTOR,
)
from .models import Article


# loads topic from txt files
def load_main_topics(path: Path = TOPIC_LINKS_FILE) -> list[str]:
    """The 12 main topics, read from the topics link file.

    This file is the single source of truth for the taxonomy. Adding a
    thirteenth category is an edit to it, not to this module.
    """
    topics = [
        urlparse(line.strip()).path.strip("/").split("/")[0]
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if not topics:
        raise ValueError(f"No main topics found in {path}")
    return topics


# strips query strings, fragments and trailing slashes so the two sources agree that /ai/x?utm=1 and /ai/x/ are one article

# tranformation example:
# /records/create-records?utm_source=topics#instructions
# ↓ remove query string
# /records/create-records
# ↓ convert to absolute URL
# https://knowledge.hubspot.com/records/create-records
# ↓ remove trailing slash if present
# https://knowledge.hubspot.com/records/create-records

def _canonical(url: str) -> str:
    url = urljoin(BASE_URL, url.split("?")[0].split("#")[0]).rstrip("/")
    return url


# pre-filter to check if page has body that needs to be fetched
def _is_english_article_url(url: str) -> bool:
    parts = urlparse(url)
    if parts.netloc != urlparse(BASE_URL).netloc:
        return False
    segments = [s for s in parts.path.split("/") if s]
    if not segments:  # the KB home page
        return False
    if segments[0] in LOCALES:
        return False
    if segments[-1] == "topics":
        return False
    return True


# GETs the 12 topics pages concurrently.
# For each div.topic-content-container, the last CSS class is the subtopic slug and the a.kb-links inside are its articles, giving each a "crm/records"-style label.
# It scopes to the container rather than selecting a.kb-link page-wide, which would also sweep in the sidebar nav.
async def discover_from_topics(client: httpx.AsyncClient) -> dict[str, Article]:
    # reads all 12 links with '/topics' endpoint added to each
    topic_urls = [
        line.strip()
        for line in TOPIC_LINKS_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    # inner function to fetch one topic page
    async def one_page(topics_url: str) -> list[tuple[str, str]]:
        response = await client.get(topics_url)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "lxml")

        # "https://knowledge.hubspot.com/ai/topics" -> "ai"
        topic = urlparse(topics_url).path.strip("/").split("/")[0]

        found: list[tuple[str, str]] = []

        # Uses CSS class to find container
        for section in soup.select(TOPIC_SECTION_SELECTOR):
            classes = [
                c
                for c in section.get("class", [])
                if c not in ("topic-content-container", "hidden")
            ]
            # if meaningful classes remain, the last one is used
            subtopic = classes[-1] if classes else "general"

            # Fins articles links inside the section usijng selctor ""a.kb-link" which:
            # Find <a> elements
            # Whose classes include kb-link
            # Only inside the current section
            for link in section.select(ARTICLE_LINK_SELECTOR):
                found.append((_canonical(link["href"]), f"{topic}/{subtopic}"))
        print(f"  topics  {topics_url} -> {len(found)} links")
        return found

    # process all topic pages concurrently
    # for each topic url it calls one page and downloads and parses its contents concurrently
    pages = await asyncio.gather(*(one_page(u) for u in topic_urls))

    articles: dict[str, Article] = {}
    for page in pages:
        for url, label in page:
            if not _is_english_article_url(url):
                continue
            articles.setdefault(url, Article(url)).topics.add(label)
    return articles


# supplies broader URL coverage and modification dates
async def discover_from_sitemap(client: httpx.AsyncClient) -> dict[str, Article]:
    # fetches HubSpot Knowledge base's sitemap
    response = await client.get(SITEMAP_URL)
    response.raise_for_status()

    # Dict result storing url to article result
    # This searches the sitemap text with a regular expression.
    # <url>: start at an opening <url> tag.
    # (.*?): capture as little content as necessary.
    # </url>: stop at the next closing </url> tag.
    articles: dict[str, Article] = {}
    for block in re.findall(r"<url>(.*?)</url>", response.text, re.DOTALL):
        # search for location tag using regular expression
        loc = re.search(r"<loc>(.*?)</loc>", block)
        if not loc:
            continue
        url = _canonical(loc.group(1))
        if not _is_english_article_url(url):
            continue

        # regex search for lastmod tag
        lastmod = re.search(r"<lastmod>(.*?)</lastmod>", block)
        articles[url] = Article(url, lastmod=lastmod.group(1) if lastmod else None)
    print(f"  sitemap {SITEMAP_URL} -> {len(articles)} English candidates")
    return articles


async def discover(client: httpx.AsyncClient) -> list[Article]:
    """Union both sources: sitemap for coverage, topics pages for taxonomy."""
    print("Discovering articles...")
    from_topics, from_sitemap = await asyncio.gather(
        discover_from_topics(client), discover_from_sitemap(client)
    )

    merged = dict(from_sitemap)
    for url, article in from_topics.items():
        merged.setdefault(url, article).topics |= article.topics

    print(
        f"  union: {len(merged)} candidates "
        f"({len(from_topics)} from topics, {len(from_sitemap)} from sitemap, "
        f"{len(set(from_topics) & set(from_sitemap))} in both)"
    )
    return sorted(merged.values(), key=lambda a: a.url)
