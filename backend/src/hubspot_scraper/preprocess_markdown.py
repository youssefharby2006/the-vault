"""Cleanup for the markdown this scraper produces, and for the markdown
developers.hubspot.com serves.

The last step before chunking, and it ran over every one of the 2,097 files the
corpus was built from, whichever way the markdown had been produced. Kept with
the scraper rather than in ingestion_pipeline because it is part of this
toolchain: extraction makes the markdown, this makes it clean, and neither is
much use without the other.

What it removes:

    the llms.txt Documentation Index banner developers.hubspot.com puts on
    every served .md, and the `--- id: ... ---` front matter under it
    MDX imports and `export const` blocks, tracked by brace depth so a
    multi-line export goes whole
    <ComponentProp>, <ComponentProps> and <Tag> calls, and JSX fragment lines
    style and script blocks, and HTML tags, but only outside code fences
    the metadata some code fences carry after the language

Code fences are left alone throughout. A ```py block containing `x = <tag>` is
example code, and stripping the tag out of it would corrupt the thing a reader
came for.

ingestion_pipeline/preprocess_markdown.py is a different pass for a different
input: markdown produced by extracting an arbitrary HTML page, which needs
images, empty links and whitespace artefacts removed and lists renormalised.
The two would fight if merged.
"""

import re

FENCE_RE = re.compile(r"(^[ \t]*```[^\n]*(?:\n|$))", re.MULTILINE)

STYLE_OR_SCRIPT_RE = re.compile(
    r"<(style|script)\b[^>]*>.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)

HTML_RE = re.compile(
    r"<!--.*?-->|<!DOCTYPE[^>]*>|</?[A-Za-z][A-Za-z0-9:-]*(?:\s[^>]*)?/?>",
    re.IGNORECASE | re.DOTALL,
)

DOCS_INDEX_RE = re.compile(
    r"\A(?:﻿)?[ \t]*>\s*## Documentation Index[^\n]*\r?\n"
    r"[ \t]*>\s*Fetch the complete documentation index[^\n]*\r?\n"
    r"[ \t]*>\s*Use this file to discover all available pages[^\n]*\r?\n+",
    re.IGNORECASE,
)

ID_FRONT_MATTER_RE = re.compile(
    r"\A[ \t]*---[ \t]*\r?\n[ \t]*id:[^\n]+\r?\n[ \t]*---[ \t]*(?:\r?\n)+",
    re.IGNORECASE,
)

CODE_FENCE_META_RE = re.compile(r"(```[A-Za-z]*)[ \t]+[^\n]*", re.MULTILINE)

MDX_COMPONENT_CALL_RE = re.compile(
    r"^[ \t]*<(?:ComponentProp|ComponentProps|Tag)\b.*$",
    re.MULTILINE,
)

JSX_FRAGMENT_LINE_RE = re.compile(
    r"^.*(?:\{<>|</>\}).*$",
    re.MULTILINE,
)

BLANK_LINES_RE = re.compile(r"\n{3,}")


def _remove_mdx_exports(markdown: str) -> str:
    """Remove top-level MDX imports/exports using brace-depth tracking."""
    output = []
    in_fence = False
    in_export = False
    brace_depth = 0

    for line in markdown.splitlines(keepends=True):
        if re.match(r"^[ \t]*```", line):
            in_fence = not in_fence

        stripped = line.lstrip()
        if not in_fence and not in_export and stripped.startswith("import "):
            continue

        if not in_fence and not in_export and stripped.startswith("export const "):
            in_export = True
            brace_depth = line.count("{") - line.count("}")
            if brace_depth <= 0 and line.rstrip().endswith(";"):
                in_export = False
            continue

        if in_export:
            brace_depth += line.count("{") - line.count("}")
            if brace_depth <= 0 and line.rstrip().endswith(";"):
                in_export = False
            continue

        output.append(line)

    return "".join(output)


def _strip_html_outside_fences(markdown: str) -> str:
    """Remove HTML tags, style/script blocks, component calls, and JSX
    fragments from parts of the document that are outside code fences."""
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
            part = MDX_COMPONENT_CALL_RE.sub("", part)
            part = JSX_FRAGMENT_LINE_RE.sub("", part)
            part = HTML_RE.sub("", part)
            part = BLANK_LINES_RE.sub("\n\n", part)
            output.append(part)

    return "".join(output)


def preprocess_markdown(markdown: str) -> str:
    """Remove HubSpot boilerplate and HTML outside triple-backtick fences."""
    markdown = DOCS_INDEX_RE.sub("", markdown, count=1)
    markdown = ID_FRONT_MATTER_RE.sub("", markdown, count=1)
    markdown = _remove_mdx_exports(markdown)
    markdown = _strip_html_outside_fences(markdown)
    markdown = CODE_FENCE_META_RE.sub(r"\1", markdown)
    markdown = BLANK_LINES_RE.sub("\n\n", markdown)
    markdown = markdown.strip()
    return markdown + "\n" if markdown else ""
