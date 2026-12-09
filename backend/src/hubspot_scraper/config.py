"""Shared configuration for the HubSpot knowledge-base scraper."""

from pathlib import Path


BASE_URL = "https://knowledge.hubspot.com"
SITEMAP_URL = f"{BASE_URL}/sitemap.xml"

HERE = Path(__file__).resolve().parent.parent
TOPIC_LINKS_FILE = HERE / "knowledge_links" / "hubspot_knowledge_links_topics.txt"
OUTPUT_DIR = HERE / "hubspot_knowledge_scrapped_md"

CONCURRENCY = 8
TIMEOUT = 30.0
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; DocumentationExtractor/1.0)"}

# If more than this share of discovered articles carry no main-topic label, the
# run stops and asks rather than deciding on its own. At small volumes dropping
# the strays is unremarkable; past this line it is a coverage decision someone
# should make deliberately.
UNLABELLED_PROMPT_THRESHOLD = 0.05

# How far ahead the winning category must be before a slug's label is
# inherited. A single uncontested vote is enough; a tie is not evidence and is
# never broken arbitrarily.
#
# Deliberately a plurality rule, not an absolute majority. `/website-and-landing-pages/`
# splits content 24, service-tools 11, ai 6, marketing-tools 4: content wins by
# a mile but holds only 49%, and a majority rule would throw it away. Meanwhile
# `/get-started/` splits 1/1/1 and has a "winner" only by dict order, which is
# exactly the guess this filter exists to refuse.
INFERENCE_MIN_LEAD = 1

# Locale prefixes in the sitemap. The MVP corpus is English only.
LOCALES = frozenset(
    "es de ja pt fr nl it pl sv fi zh-tw da no ko th zh-cn".split()
)

# The article listing on a `/topics` page. Each container's last CSS class is
# the subtopic slug; `a.kb-link` inside it are the articles. Deliberately not
# `a.kb-link` page-wide, which would also match the unrelated sidebar nav.
TOPIC_SECTION_SELECTOR = "div.topic-content-container"
ARTICLE_LINK_SELECTOR = "a.kb-link"

# The article page itself.
BODY_SELECTOR = "#post-body"
TITLE_SELECTOR = "h1"
UPDATED_SELECTOR = "[class*=updated]"
TAG_SELECTOR = ".blog-post-topic-wrapper"

# Stripped from the body before conversion. `.ss-icon-font` renders icon
# glyph names as literal words ("verticalMenuIcon") in the middle of sentences;
# TAG_SELECTOR is the trailing topic chip, captured as metadata instead.
NOISE_SELECTORS = (
    "script",
    "style",
    "noscript",
    "iframe",
    ".ss-icon-font",
    TAG_SELECTOR,
)
