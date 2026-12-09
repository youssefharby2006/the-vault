"""Turn a fetched HTML page into just its article, as markdown.

This is the structural half of cleaning. It answers "which part of this page is
the content", which is a question about the document tree: what sits inside the
article element, what sits inside nav, aside or footer, what repeats on every
page of the site. Navigation, sidebars, footers, cookie banners, chat widgets,
share rails, ads and related-article strips all go here.

It has to run on HTML. Once a page has been converted to markdown that structure
is gone, and a nav item is no longer distinguishable from a bulleted list of
links inside the article. preprocess_markdown.py is the syntactic half and runs
after this one, on the markdown this produces.

Precision is favoured over recall on purpose. Dropping a marginal paragraph
costs one paragraph. Keeping the cookie banner puts it in the index, where it
competes for retrieval against real answers and gets cited to a consultant.
"""

from __future__ import annotations

import logging
import re

import trafilatura

log = logging.getLogger(__name__)

# Whole lines that survive structural extraction often enough to be worth naming.
# Deliberately anchored and deliberately short: these match a line that IS the
# widget, never a line that mentions one, so a sentence about live chat in a
# support article is kept while a stray "Chat with us" button is not.
#
# Extend this when something leaks. Do not loosen the anchors.
WIDGET_LINE_RE = re.compile(
    r"""^\s*(?:
          was\s+th(?:is|e)\s+(?:article|page|content)\s+helpful.*
        | (?:yes|no)\s*/\s*(?:yes|no)
        | chat\s+with\s+(?:us|sales|support)
        | (?:start\s+a\s+)?live\s+chat
        | we(?:'re| are)\s+(?:online|offline|here\s+to\s+help)
        | (?:accept|reject|manage)\s+(?:all\s+)?cookies?
        | we\s+use\s+cookies.*
        | (?:share|print)\s+th(?:is|e)\s+(?:article|page)
        | (?:subscribe|sign\s+up)\s+to\s+(?:our\s+)?newsletter
        | back\s+to\s+top
        | skip\s+to\s+(?:main\s+)?content
      )\s*$""",
    re.IGNORECASE | re.VERBOSE | re.MULTILINE,
)

BLANK_LINES_RE = re.compile(r"\n{3,}")


def _drop_widget_lines(markdown: str) -> str:
    return BLANK_LINES_RE.sub("\n\n", WIDGET_LINE_RE.sub("", markdown))


def extract_main_content(html: str, url: str | None = None) -> str | None:
    """The article in `html` as markdown, or None if there is no article.

    None is a real answer, not a failure to handle: a search-results page, a
    login wall or a pure navigation index has no main content, and returning
    nothing is what keeps it out of the corpus. The caller decides whether to
    fall back to another fetcher or to skip the document.
    """
    if not html or not html.strip():
        return None

    try:
        extracted = trafilatura.extract(
            html,
            url=url,
            output_format="markdown",
            favor_precision=True,
            include_comments=False,
            include_tables=True,
            include_links=True,
            include_images=False,
            include_formatting=True,
        )
    except Exception:
        # trafilatura parses hostile input from the open web. A parser crash is
        # this one page failing, never the run.
        log.exception("extraction crashed for %s", url)
        return None

    if not extracted:
        log.info("no main content found: %s", url)
        return None

    cleaned = _drop_widget_lines(extracted).strip()

    if not cleaned:
        log.info("page was entirely chrome: %s", url)
        return None

    return cleaned + "\n"
