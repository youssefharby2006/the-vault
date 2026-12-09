import argparse
import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from chunker.preprocess_markdown import preprocess_markdown
from web_scrapping.hubspot_knowledge_base.hubspot_scraper import scrape_first_n

OUTPUT_DIR = Path(__file__).resolve().parent / "test_post_ingested_output"


async def scrape_and_preprocess(n: int, output_dir: Path = OUTPUT_DIR) -> list[str]:
    scraped_markdown = await scrape_first_n(n)
    cleaned_markdown = [preprocess_markdown(item) for item in scraped_markdown]

    output_dir.mkdir(parents=True, exist_ok=True)
    for index, markdown in enumerate(cleaned_markdown, start=1):
        output_path = output_dir / f"article_{index:03d}_preprocessed.md"
        output_path.write_text(markdown, encoding="utf-8")

    return cleaned_markdown


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="number of articles to scrape and preprocess (default: 50)",
    )
    args = parser.parse_args()

    cleaned_markdown = await scrape_and_preprocess(args.limit)
    print(f"Wrote {len(cleaned_markdown)} preprocessed documents to {OUTPUT_DIR}")


if __name__ == "__main__":
    asyncio.run(main())
