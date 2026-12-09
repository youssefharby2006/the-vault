"""Turn a Vault answer into the Slack message that carries it.

Slack does not render Markdown. It renders "mrkdwn", a smaller dialect, and
it caps a section block at 3000 characters and a message at 50 blocks. This
module does that translation and that splitting, and nothing else.

The translation is done on prose only. A fenced code block or a piece of
inline code is escaped and left alone: a `# comment` inside a script is not a
heading and a `- flag` is not a bullet, and the answers this product writes
are full of both. Fences are also kept whole, or cut and re-fenced, when an
answer is split into sections, so no section ever opens a code block that a
later one closes.
"""

import re

from .vault_client import Answer, Source

SECTION_LIMIT = 3000
MAX_BLOCKS = 50
QUESTION_PREVIEW_LIMIT = 500
NOTIFICATION_PREVIEW_LIMIT = 200

# A fenced block, or one span of inline code. Matched first, so nothing below
# ever sees the inside of either.
_CODE = re.compile(r"(```.*?```|`[^`\n]+`)", re.DOTALL)
_FENCE_OPEN = re.compile(r"^```[^\n`]*\n?")
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_STRIKE = re.compile(r"~~(.+?)~~")
# One star each side, not touching another star, and the text inside not
# starting or ending with a space, which is CommonMark's rule and what keeps
# a stray star in prose from italicising half a paragraph. Runs after bullets
# have been converted, so a line's leading `* ` is never its opening star.
_ITALIC = re.compile(r"(?<![\w*\\])\*(?![\s*])(.+?)(?<![\s*])\*(?![\w*])")
# [ \t] rather than \s inside a line: \s also matches the newline, and would
# swallow the blank line that separates a heading from its paragraph.
_HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", re.MULTILINE)
_BULLET = re.compile(r"^([ \t]*)[-*+][ \t]+", re.MULTILINE)
_QUOTE = re.compile(r"^&gt;", re.MULTILINE)
_TABLE_ROW = re.compile(r"^[ \t]*\|.*\|[ \t]*$")
_TABLE_RULE = re.compile(r"^[ \t]*\|?[ \t]*:?-{2,}:?[ \t]*(\|[ \t]*:?-{2,}:?[ \t]*)*\|?[ \t]*$")


def escape(text: str) -> str:
    """Escape the three characters Slack treats as markup."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _heading(match: re.Match[str]) -> str:
    # The whole heading is bold, so any bold inside it would only end the
    # bold early: `## Setting up a **workflow**` must not become
    # `*Setting up a *workflow*`.
    return f"*{match.group(1).replace('*', '').strip()}*"


def _bold(match: re.Match[str]) -> str:
    return f"*{match.group(1) or match.group(2)}*"


def _table(lines: list[str]) -> str:
    """A Markdown table as a monospace block, columns padded to line up.

    Slack has no tables. Left as prose the pipes come through raw; in a code
    block they at least read as columns.
    """
    rows = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in lines
        if not _TABLE_RULE.match(line)
    ]
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    widths = [max(len(row[column]) for row in rows) for column in range(width)]
    body = "\n".join(
        " | ".join(cell.ljust(widths[column]) for column, cell in enumerate(row)).rstrip()
        for row in rows
    )
    return f"```\n{body}\n```"


def _tables(text: str) -> str:
    out: list[str] = []
    table: list[str] = []
    for line in text.split("\n"):
        if _TABLE_ROW.match(line):
            table.append(line)
            continue
        if table:
            out.append(_table(table))
            table = []
        out.append(line)
    if table:
        out.append(_table(table))
    return "\n".join(out)


def _prose(text: str) -> str:
    text = escape(text)
    text = _tables(text)
    text = _LINK.sub(r"<\2|\1>", text)
    text = _BULLET.sub(r"\1• ", text)
    text = _ITALIC.sub(r"_\1_", text)
    text = _BOLD.sub(_bold, text)
    text = _STRIKE.sub(r"~\1~", text)
    text = _HEADING.sub(_heading, text)
    text = _QUOTE.sub(">", text)
    return text


def _code(text: str) -> str:
    if text.startswith("```"):
        # Slack shows a language tag as the block's first line of text.
        text = _FENCE_OPEN.sub("```\n", text, count=1)
    return escape(text)


def _segments(text: str) -> list[tuple[bool, str]]:
    """(is_code, text) pairs, in order. An unclosed fence runs to the end."""
    segments: list[tuple[bool, str]] = []
    for index, part in enumerate(_CODE.split(text)):
        if not part:
            continue
        is_code = index % 2 == 1
        if not is_code and "```" in part:
            before, _, rest = part.partition("```")
            if before:
                segments.append((False, before))
            segments.append((True, "```" + rest + "\n```"))
            continue
        segments.append((is_code, part))
    return segments


def to_mrkdwn(text: str) -> str:
    """Convert the Markdown the model writes into Slack mrkdwn.

    Citation markers such as [1] pass through unchanged, so they still match
    the numbers in the sources list. Code is escaped and otherwise untouched.
    """
    return "".join(_code(part) if is_code else _prose(part) for is_code, part in _segments(text))


def to_plain(text: str) -> str:
    """The answer with its markup removed, for the notification preview.

    The preview is what a phone shows and what a screen reader reads first;
    it should be words, not asterisks.
    """
    pieces: list[str] = []
    for is_code, part in _segments(text):
        if is_code:
            if part.startswith("```"):
                part = _FENCE_OPEN.sub("", part, count=1).removesuffix("```")
            else:
                part = part.strip("`")
            pieces.append(part)
            continue
        part = _LINK.sub(r"\1", part)
        part = _HEADING.sub(r"\1", part)
        part = _BULLET.sub(r"\1", part)
        part = _BOLD.sub(lambda m: m.group(1) or m.group(2), part)
        part = _STRIKE.sub(r"\1", part)
        part = _ITALIC.sub(r"\1", part)
        pieces.append(part)
    return "".join(pieces)


def _cut(part: str, limit: int) -> list[str]:
    """Pieces of at most `limit` characters. A fenced block is re-fenced."""
    if not part.startswith("```"):
        return [part[i:i + limit] for i in range(0, len(part), limit)]
    inner = part[3:].strip("\n")
    if inner.endswith("```"):
        inner = inner[:-3].rstrip("\n")
    step = limit - 8  # room for "```\n" and "\n```"
    return [f"```\n{inner[i:i + step]}\n```" for i in range(0, max(len(inner), 1), step)]


def _pack(parts: list[str], separator: str, limit: int) -> list[str]:
    """Join parts back together into strings of at most `limit` characters.

    Parts are kept whole when they fit. A single part longer than the limit
    is cut, because there is no better boundary left to use.
    """
    pieces: list[str] = []
    current = ""

    for part in parts:
        if len(part) > limit:
            if current:
                pieces.append(current)
                current = ""
            cut = _cut(part, limit)
            pieces.extend(cut[:-1])
            part = cut[-1]

        if not current:
            candidate = part
        else:
            candidate = f"{current}{separator}{part}"

        if len(candidate) <= limit:
            current = candidate
        else:
            pieces.append(current)
            current = part

    if current:
        pieces.append(current)
    return pieces


def _paragraphs(text: str) -> list[str]:
    """Paragraphs, with every fenced block one paragraph of its own."""
    parts: list[str] = []
    for is_code, part in _segments(text):
        if is_code and part.startswith("```"):
            parts.append(part.strip("\n"))
            continue
        parts.extend(paragraph for paragraph in part.split("\n\n") if paragraph.strip("\n"))
    # Prose beside a fence keeps its own newlines; the join supplies the gap.
    return [part.strip("\n") for part in parts]


def split_paragraphs(text: str, limit: int = SECTION_LIMIT) -> list[str]:
    return _pack(_paragraphs(text), "\n\n", limit)


def split_lines(text: str, limit: int = SECTION_LIMIT) -> list[str]:
    return _pack(text.split("\n"), "\n", limit)


def sources_text(sources: list[Source]) -> str:
    """One numbered line per source, linked when the source has a URL.

    An external source says so on its line, so the label survives however the
    message is quoted or forwarded.
    """
    lines = ["*Sources*"]
    for source in sources:
        title = escape(source.title.strip()) or f"Source {source.id}"
        line = f"[{source.id}] <{escape(source.url)}|{title}>" if source.url else f"[{source.id}] {title}"
        if source.external:
            line += "  _(external: public web page)_"
        lines.append(line)
    return "\n".join(lines)


def _shorten(text: str, limit: int) -> str:
    single_line = " ".join(text.split())
    if len(single_line) <= limit:
        return single_line
    return single_line[: limit - 1] + "…"


def _section(text: str) -> dict[str, object]:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def _context(text: str) -> dict[str, object]:
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": text}]}


def external_notice(sources: list[Source]) -> str | None:
    """The label an externally sourced answer carries, or None for an internal one.

    FR-13: an answer built on public web pages is labelled, visibly, every
    time. It goes above the answer, not below the sources, because a reader
    on a phone sees the top of a long message and may never reach its end.
    """
    external = sum(source.external for source in sources)
    if not external:
        return None
    if external == len(sources):
        return (
            ":globe_with_meridians: *Externally sourced.* The company knowledge "
            "base did not cover this, so this answer is grounded in public web "
            "pages, not in company knowledge."
        )
    return (
        ":globe_with_meridians: *Partly externally sourced.* Some of this answer "
        "is grounded in public web pages; the sources marked external are not "
        "company knowledge."
    )


def build_message(question: str, answer: Answer, user_id: str) -> dict[str, object]:
    """The keyword arguments for respond(): the answer, posted in the channel."""
    asked = escape(_shorten(question, QUESTION_PREVIEW_LIMIT))
    blocks: list[dict[str, object]] = [_context(f"<@{user_id}> asked: {asked}")]

    notice = external_notice(answer.sources)
    if notice:
        blocks.append(_context(notice))

    body = to_mrkdwn(answer.text).strip() or "The Vault returned an empty answer."
    for piece in split_paragraphs(body):
        blocks.append(_section(piece))

    if answer.sources:
        blocks.append({"type": "divider"})
        for piece in split_lines(sources_text(answer.sources)):
            blocks.append(_section(piece))

    if len(blocks) > MAX_BLOCKS:
        blocks = blocks[: MAX_BLOCKS - 1]
        blocks.append(_context("Answer truncated: it was too long for one Slack message."))

    preview = _shorten(escape(to_plain(answer.text)), NOTIFICATION_PREVIEW_LIMIT)
    if notice:
        preview = f"[External] {preview}"
    return {
        "response_type": "in_channel",
        "text": preview,
        "blocks": blocks,
    }
