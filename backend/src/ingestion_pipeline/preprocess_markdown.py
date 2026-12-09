"""Syntactic cleanup for the markdown that extraction produces.

The second half of cleaning. extract.py has already answered the structural
question of which part of the page is the article, using the HTML tree; by the
time text reaches here that tree is gone and a nav item is indistinguishable
from a bulleted list of links inside the article. So this pass does not try to
remove page chrome. It removes what is markup rather than content, and repairs
the line damage that HTML-to-markdown conversion leaves behind.

Everything here is fence-aware. Indentation, angle brackets and double spaces
are all meaningful inside a code sample, and nothing in this module has any
business editing one.

This file used to also carry rules for MDX source files fetched from
developers.hubspot.com: import and export statements, <ComponentProp> calls,
JSX fragments, an `id:` front matter block, a documentation-index blockquote.
Those describe a different input, raw .md straight from a repository, which
reaches the Vault through the internal ingestion path rather than through this
one. They were removed rather than kept dormant, because a rule that never
fires on the input a module actually receives is a rule the next reader has to
work out the irrelevance of. Recover them from git if the internal path wants
its own pass.
"""

import re

FENCE_RE = re.compile(r"(^[ \t]*```[^\n]*(?:\n|$))", re.MULTILINE)

STYLE_OR_SCRIPT_RE = re.compile(
    r"<(style|script)\b[^>]*>.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)

# Only real HTML element names. Matching any word-shaped thing in angle brackets
# silently deleted documentation placeholders written in prose (<your-portal-id>,
# <your-api-key>), and API documentation is full of those. A chunk with the
# placeholder removed answers "what do I put here" with a blank.
HTML_TAGS = (
    "a|abbr|address|area|article|aside|audio|b|base|bdi|bdo|blockquote|body|br|"
    "button|canvas|caption|cite|code|col|colgroup|data|datalist|dd|del|details|"
    "dfn|dialog|div|dl|dt|em|embed|fieldset|figcaption|figure|footer|form|h1|h2|"
    "h3|h4|h5|h6|head|header|hgroup|hr|html|i|iframe|img|input|ins|kbd|label|"
    "legend|li|link|main|map|mark|menu|meta|meter|nav|noscript|object|ol|optgroup|"
    "option|output|p|param|picture|pre|progress|q|rp|rt|ruby|s|samp|script|search|"
    "section|select|slot|small|source|span|strong|style|sub|summary|sup|svg|table|"
    "tbody|td|template|textarea|tfoot|th|thead|time|title|tr|track|u|ul|var|video|wbr"
)

HTML_RE = re.compile(
    r"<!--.*?-->|<!DOCTYPE[^>]*>|</?(?:" + HTML_TAGS + r")(?:\s[^>]*)?/?>",
    re.IGNORECASE | re.DOTALL,
)

# Images carry no text an embedding can use, and their alt text is usually a
# filename or "image". Every form is matched, because the fallback extractor can
# emit any of them.
IMAGE_RE = re.compile(
    r"!\[[^\]]*\]\((?:[^()]|\([^()]*\))*\)"   # ![alt](url "title")
    r"|!\[[^\]]*\]\[[^\]]*\]"                 # ![alt][ref]
    r"|!\[[^\]]*\]",                          # ![alt] left bare
)

# An image wrapped in a link leaves "[](href)" once the image is gone.
EMPTY_LINK_RE = re.compile(r"\[[ \t]*\]\((?:[^()]|\([^()]*\))*\)")

# A reference definition for an image nobody links to any more.
IMAGE_DEFINITION_RE = re.compile(
    r"^[ \t]*\[[^\]]+\]:[ \t]*\S+\.(?:png|jpe?g|gif|svg|webp|avif|bmp|ico)[^\n]*$",
    re.IGNORECASE | re.MULTILINE,
)

BLANK_LINES_RE = re.compile(r"\n{3,}")

# Removing an inline image leaves the spaces that surrounded it. Anchored
# between two non-space characters so leading indentation, which is structural
# in markdown, is never touched.
INNER_SPACES_RE = re.compile(r"(?<=\S)[ \t]{2,}(?=\S)")

# Conversion strands a space before punctuation when it drops an inline element:
# "Timing & Notifications* , and". Requires a non-space before the gap and
# whitespace after the mark, so a list marker ("1. item") and a decimal are both
# left alone.
SPACE_BEFORE_PUNCT_RE = re.compile(r"(?<=\S)[ \t]+([,.;:!?])(?=[ \t]|$)", re.MULTILINE)

EMPTY_BULLET_RE = re.compile(r"^[ \t]*[-*+][ \t]*$")
BULLET_RE = re.compile(r"^[ \t]*[-*+][ \t]+")
LIST_ITEM_RE = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+")
FENCE_LINE_RE = re.compile(r"^[ \t]*```")

# Four leading spaces is an indented code block in markdown. Conversion produces
# them for callouts and pull-quotes that were styled boxes in the HTML, and the
# chunker then fences the line as code: a sentence of prose ends up indexed as a
# code sample. Indentation that belongs to a list is a different thing and is
# left alone, which is what LIST_ITEM_RE distinguishes.
INDENTED_RE = re.compile(r"^[ \t]{4,}(?=\S)")


def _strip_markup_outside_fences(markdown: str) -> str:
    """Remove images, HTML and conversion spacing from everything but code."""
    parts = FENCE_RE.split(markdown)
    output = []
    in_fence = False

    for part in parts:
        if FENCE_RE.fullmatch(part):
            in_fence = not in_fence
            output.append(part)
        elif in_fence:
            output.append(part)
        else:
            part = STYLE_OR_SCRIPT_RE.sub("", part)
            part = IMAGE_RE.sub("", part)
            part = EMPTY_LINK_RE.sub("", part)
            part = IMAGE_DEFINITION_RE.sub("", part)
            part = HTML_RE.sub("", part)
            part = INNER_SPACES_RE.sub(" ", part)
            part = SPACE_BEFORE_PUNCT_RE.sub(r"\1", part)
            part = BLANK_LINES_RE.sub("\n\n", part)
            output.append(part)

    return "".join(output)


def _continues_a_list(lines: list[str], index: int) -> bool:
    """Whether the indented line at `index` belongs to the list above it.

    Indentation under a list item is that item's continuation and carries
    meaning. Indentation under a paragraph is conversion debris. The nearest
    non-blank line above says which this is.
    """
    for previous in reversed(lines[:index]):
        if not previous.strip():
            continue
        return bool(LIST_ITEM_RE.match(previous) or INDENTED_RE.match(previous))

    return False


def _normalise_whitespace(markdown: str) -> str:
    """Repair the line damage that HTML-to-markdown conversion leaves behind.

    Nested markup (a link inside a span inside a list item) converts to a bare
    bullet followed by blank lines and a deeply indented fragment:

        -

            [Marketing Hub](https://...)
          Professional, Enterprise

    Two things are wrong with that. The bullet has no content, and the fragment
    carries four or more leading spaces, which markdown reads as an indented
    code block. That matters here because the chunker treats code differently
    from prose, so a product name ends up chunked as a code sample.
    """
    lines = markdown.splitlines()
    output: list[str] = []
    index = 0
    in_fence = False

    while index < len(lines):
        line = lines[index]

        if FENCE_LINE_RE.match(line):
            in_fence = not in_fence
            output.append(line.rstrip())
            index += 1
            continue

        if in_fence:
            output.append(line)
            index += 1
            continue

        if not EMPTY_BULLET_RE.match(line):
            if not line.strip():
                # A whitespace-only line becomes genuinely empty, so the
                # blank-line collapse can see it.
                output.append("")
            elif (
                INDENTED_RE.match(line)
                and not LIST_ITEM_RE.match(line)
                and not _continues_a_list(lines, index)
            ):
                output.append(line.strip())
            else:
                output.append(line.rstrip())
            index += 1
            continue

        # An empty bullet: absorb the indented fragments that belong to it.
        index += 1
        parts: list[str] = []
        # Whether a blank line was consumed since the last fragment. The blank
        # separating a list from the paragraph after it has to survive, or that
        # paragraph parses as part of the final list item.
        pending_blank = False

        while index < len(lines):
            candidate = lines[index]

            if not candidate.strip():
                pending_blank = True
                index += 1
                continue
            if FENCE_LINE_RE.match(candidate):
                break
            # A new bullet, or text back at the left margin, ends this item.
            if BULLET_RE.match(candidate) or EMPTY_BULLET_RE.match(candidate):
                break
            if not candidate.startswith((" ", "\t")):
                break

            parts.append(candidate.strip())
            pending_blank = False
            index += 1

        output.append(f"- {' '.join(parts)}" if parts else "-")

        if pending_blank:
            output.append("")

    return "\n".join(output)


def preprocess_markdown(markdown: str) -> str:
    """Clean markdown: no images, no HTML, no conversion debris."""
    markdown = _strip_markup_outside_fences(markdown)
    markdown = _normalise_whitespace(markdown)
    markdown = BLANK_LINES_RE.sub("\n\n", markdown)
    markdown = markdown.strip()
    return markdown + "\n" if markdown else ""
