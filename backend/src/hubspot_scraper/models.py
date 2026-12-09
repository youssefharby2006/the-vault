"""Data models shared by scraper stages."""

from dataclasses import dataclass, field
from urllib.parse import urlparse


@dataclass
class Article:
    """One knowledge-base article, as discovered before it is fetched."""

    url: str
    topics: set[str] = field(default_factory=set)  # "topic/subtopic" labels
    lastmod: str | None = None  # sitemap <lastmod>, ISO date

    # Filled in by classify(). `primary_topic` is one of the 12 and decides
    # where the file lands; `topic_source` records how it was arrived at.
    primary_topic: str | None = None
    topic_source: str = "hubspot"  # "hubspot" | "inferred"

    @property
    def slug(self) -> str:
        """First URL path segment: HubSpot's legacy per-product grouping."""
        segments = [s for s in urlparse(self.url).path.split("/") if s]
        return segments[0] if segments else ""

    @property
    def categories(self) -> set[str]:
        """The main topics this article was labelled with, if any."""
        return {topic.split("/")[0] for topic in self.topics}


@dataclass
class Classification:
    """The discovered set, split by how each article got its main topic."""

    labelled: list[Article]  # HubSpot's own topics pages said so
    inferred: list[Article]  # derived from the URL slug's labelled siblings
    unmappable: list[Article]  # no label, no usable slug evidence

    @property
    def total(self) -> int:
        return len(self.labelled) + len(self.inferred) + len(self.unmappable)

    @property
    def unlabelled_share(self) -> float:
        if not self.total:
            return 0.0
        return (len(self.inferred) + len(self.unmappable)) / self.total


@dataclass
class Extracted:
    title: str
    body: str
    last_updated: str | None
    tags: list[str]
