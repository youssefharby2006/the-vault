"""What the knowledge base currently contains, from the scraper's own discovery.

Deliberately thin. The work is `hubspot_scraper.discovery`, which is the code
that built the corpus: it knows which sitemap to read, which URLs are English
articles rather than localised copies or topic landing pages, and how to
canonicalise them so they match what is indexed. Reimplementing any of that
would be a second opinion about what counts as an article, and the two would
disagree eventually.

All this adds is the shape the sweep needs: the scraper's discovery is async
because it fetches twelve topic pages concurrently, and the sweep runs on a
worker thread. And the sweep wants the sitemap alone, not the union with the
topics pages, because it needs `lastmod` and coverage rather than taxonomy.
"""

from __future__ import annotations

import asyncio
import logging

import httpx

from hubspot_scraper.config import BASE_URL, HEADERS, TIMEOUT
from hubspot_scraper.discovery import discover_from_sitemap
from hubspot_scraper.models import Article

log = logging.getLogger(__name__)

# Re-exported so callers do not reach into the scraper for one constant.
BASE_URL = BASE_URL

# The scraper's own model. `Article` carries the url and the sitemap lastmod,
# which is everything the sweep compares against.
Listing = Article


async def _discover() -> dict[str, Article]:
    async with httpx.AsyncClient(
        headers=HEADERS, follow_redirects=True, timeout=TIMEOUT
    ) as client:
        return await discover_from_sitemap(client)


def fetch_sitemap() -> dict[str, Listing]:
    """Every English article the knowledge base advertises, by URL.

    Raises when the sitemap yields nothing. An empty sitemap and a knowledge
    base that has been deleted look identical from here, and only one of them
    has ever happened: treating it as the second would mark the whole corpus
    missing in a single pass.
    """
    listings = asyncio.run(_discover())

    if not listings:
        raise RuntimeError(
            "The knowledge-base sitemap yielded no article URLs. Refusing to "
            "treat that as a corpus that has gone away."
        )

    return listings
