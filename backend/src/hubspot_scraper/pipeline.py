"""Scrape the HubSpot Knowledge Base into cleaned Markdown.

Every article written belongs to exactly one of the 12 main topics listed in
`knowledge_links/hubspot_knowledge_links_topics.txt`. That topic is the first
path segment of the output, so the tree on disk is the taxonomy rather than
HubSpot's legacy per-product URL slugs (`/chatflows/`, `/contracts/`, and the
90-odd others, several of which are HubSpot's own typos).

Pipeline, in order:

  1. discover  - union of the 12 `/topics` pages (gives each article its
                 topic/subtopic labels) and the English sitemap (gives wider
                 coverage plus a `lastmod` date).
  2. classify  - give every article one primary topic from the 12. Articles the
                 topics pages never labelled inherit one from their URL slug, by
                 majority vote of the labelled articles sharing that slug.
                 Anything still unplaced is dropped, never guessed.
  3. fetch     - one HTTP GET per article, bounded concurrency, retried.
  4. extract   - scope to the article body, drop noise, absolutise links,
                 convert to Markdown faithfully.
  5. write     - one .md file per article under its primary topic, with YAML
                 frontmatter carrying provenance.

A page with no article body is not an article (topic landing pages appear in
the sitemap); it is skipped and counted, never written as an empty file.

Inference is recorded, not hidden. `topic_source: inferred` in the frontmatter
distinguishes a topic this script derived from one HubSpot actually asserted,
so a citation can never present a guess as the source's own classification.

When the unlabelled share exceeds UNLABELLED_PROMPT_THRESHOLD the run stops and
asks. At that volume, dropping the strays or filing them under an inferred
topic is a corpus-coverage decision, not a scraping detail.

Run:
    python scrape_knowledge.py                     # scrape everything, skip existing
    python scrape_knowledge.py --limit 20          # smoke test
    python scrape_knowledge.py --force             # re-scrape files already on disk
    python scrape_knowledge.py --clean             # delete the output tree first
    python scrape_knowledge.py --list-only         # print the classified set, fetch nothing
    python scrape_knowledge.py --unlabelled infer  # answer the prompt up front
    python scrape_knowledge.py --unlabelled skip   # strict: only what HubSpot labelled
"""

import argparse
import asyncio
import shutil
from collections import Counter

import httpx

from .classification import classify, report_classification, resolve_unlabelled
from .config import CONCURRENCY, HEADERS, OUTPUT_DIR, TIMEOUT
from .discovery import discover, load_main_topics
from .extraction import extract
from .fetching import fetch
from .models import Article
from .writing import output_path, render


async def scrape_one(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    article: Article,
    force: bool,
) -> str:
    """Scrape a single article. Returns an outcome tag for the run summary."""
    path = output_path(article)
    if path.exists() and not force:
        return "skipped-existing"

    async with semaphore:
        try:
            response = await fetch(client, article.url)
        except Exception as error:  # noqa: BLE001 - one bad URL must not stop the run
            print(f"  FAILED  {article.url}: {type(error).__name__}: {error}")
            return "failed"

    extracted = extract(response.text, article.url)
    if extracted is None:
        return "not-an-article"

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(article, extracted), encoding="utf-8")
    return "written"


async def _scrape_markdown(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    article: Article,
) -> str | None:
    """Fetch and render one article without writing it to disk."""
    async with semaphore:
        try:
            response = await fetch(client, article.url)
        except Exception as error:  # noqa: BLE001 - skip one bad URL
            print(f"  FAILED  {article.url}: {type(error).__name__}: {error}")
            return None

    extracted = extract(response.text, article.url)
    return render(article, extracted) if extracted is not None else None


async def scrape_first_n(n: int) -> list[str]:
    """Scrape the first *n* classified articles and return their Markdown.

    Articles are ordered by URL, matching the command-line pipeline. Pages that
    fail to download or do not contain an article body are skipped. Nothing is
    written to disk.
    """
    if n < 0:
        raise ValueError("n must be zero or greater")
    if n == 0:
        return []

    async with httpx.AsyncClient(
        headers=HEADERS, follow_redirects=True, timeout=TIMEOUT
    ) as client:
        discovered = await discover(client)
        result = classify(discovered, load_main_topics())
        articles = sorted(result.labelled + result.inferred, key=lambda a: a.url)[:n]
        semaphore = asyncio.Semaphore(CONCURRENCY)
        results = await asyncio.gather(
            *(_scrape_markdown(client, semaphore, article) for article in articles)
        )

    return [markdown for markdown in results if markdown is not None]


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, help="scrape at most N articles")
    parser.add_argument("--force", action="store_true", help="re-scrape existing files")
    parser.add_argument("--clean", action="store_true", help="delete the output tree first")
    parser.add_argument("--list-only", action="store_true", help="classify, then stop")
    parser.add_argument(
        "--unlabelled",
        choices=("infer", "skip", "ask"),
        default="ask",
        help="what to do with articles HubSpot never labelled (default: ask if over threshold)",
    )
    args = parser.parse_args()

    main_topics = load_main_topics()
    print(f"Main topics ({len(main_topics)}): {', '.join(main_topics)}")

    async with httpx.AsyncClient(
        headers=HEADERS, follow_redirects=True, timeout=TIMEOUT
    ) as client:
        articles = await discover(client)

        result = classify(articles, main_topics)
        report_classification(result)

        decision = resolve_unlabelled(result, args.unlabelled)
        selected = result.labelled + (result.inferred if decision == "infer" else [])
        selected.sort(key=lambda a: a.url)

        dropped = result.total - len(selected)
        print(
            f"\n  keeping {len(selected)} articles, dropping {dropped} "
            f"({decision} for unlabelled)"
        )

        if args.limit:
            selected = selected[: args.limit]

        if args.list_only:
            for article in selected:
                print(
                    article.url,
                    f"[{article.primary_topic}/{article.topic_source}]",
                    article.lastmod or "",
                )
            return

        if args.clean and OUTPUT_DIR.exists():
            print(f"\nRemoving {OUTPUT_DIR}")
            shutil.rmtree(OUTPUT_DIR)

        print(f"\nScraping {len(selected)} articles into {OUTPUT_DIR}...")
        semaphore = asyncio.Semaphore(CONCURRENCY)
        outcomes = await asyncio.gather(
            *(scrape_one(client, semaphore, a, args.force) for a in selected)
        )

    print("\nDone.")
    for outcome in ("written", "skipped-existing", "not-an-article", "failed"):
        count = outcomes.count(outcome)
        if count:
            print(f"  {outcome:18} {count}")

    written_by_topic = Counter(
        a.primary_topic for a, o in zip(selected, outcomes) if o == "written"
    )
    if written_by_topic:
        print("\n  written per main topic:")
        for topic, count in sorted(written_by_topic.items()):
            print(f"    {topic:22} {count}")
