"""Build output paths and render scraped articles as Markdown files."""

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from .config import OUTPUT_DIR
from .models import Article, Extracted


def output_path(article: Article) -> Path:
    """Main topic first, then the URL path.

    /chatflows/a-guide-to-bot-actions, labelled service-tools, becomes
    service-tools/chatflows/a-guide-to-bot-actions.md

    The slug is kept as the middle segment because it groups a product's
    articles together and keeps filenames unique across categories.
    """
    if not article.primary_topic:
        raise ValueError(f"Article was never classified: {article.url}")

    segments = [
        re.sub(r'[<>:"/\\|?*]', "-", s)
        for s in urlparse(article.url).path.split("/")
        if s
    ]
    return OUTPUT_DIR.joinpath(
        article.primary_topic, *segments[:-1], f"{segments[-1]}.md"
    )


def _yaml_scalar(value: str) -> str:
    """Double-quoted YAML scalar, safe for any title."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render(article: Article, extracted: Extracted) -> str:
    """Frontmatter carrying provenance, then the article body."""
    lines = [
        "---",
        f"title: {_yaml_scalar(extracted.title)}",
        f"source_url: {_yaml_scalar(article.url)}",
        f"primary_topic: {_yaml_scalar(article.primary_topic or '')}",
        f"topic_source: {article.topic_source}",
        f"content_hash: {hashlib.sha256(extracted.body.encode('utf-8')).hexdigest()}",
        f"fetched_at: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
    ]
    if extracted.last_updated:
        lines.append(f"last_updated: {_yaml_scalar(extracted.last_updated)}")
    if article.lastmod:
        lines.append(f"sitemap_lastmod: {_yaml_scalar(article.lastmod)}")
    for name, values in (("topics", sorted(article.topics)), ("tags", extracted.tags)):
        if values:
            lines.append(f"{name}:")
            lines.extend(f"  - {_yaml_scalar(v)}" for v in values)
    lines += ["---", "", f"# {extracted.title}", "", extracted.body, ""]
    return "\n".join(lines)
