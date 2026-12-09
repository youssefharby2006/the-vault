"""Text-shaped uploads: Markdown, JSON, logs, code and HTML, read by the connector itself."""

from __future__ import annotations

import pytest

from clickup import config
from clickup.readers import (
    HTML_TYPES,
    TEXT_TYPES,
    UnreadableDocument,
    is_text_type,
    supported_extensions,
    to_markdown,
)


class TestTextShapedTypes:
    def test_a_text_file_written_in_markdown_is_demoted_too(self):
        """People save notes as .txt with `#` headings. The task name is the
        page's `#`, and a corpus page has exactly one."""
        notes = b"# Migration notes\n\nThe cutover is Friday.\n\n## Rollback\n\nRestore it.\n"

        out = to_markdown(notes, "txt", filename="notes.txt")

        assert out.startswith("## Migration notes")
        assert "\n### Rollback" in out
        assert not out.startswith("# ")

    def test_a_plain_text_file_is_untouched(self):
        plain = b"Weekly sync\n\nDecisions\n* Stages stay as defaults.\n"

        assert to_markdown(plain, "txt", filename="n.txt") == plain.decode().strip()

    def test_markdown_passes_through_with_its_headings_one_level_down(self):
        # The page's `#` is the task name; a document's own title sits under it.
        assert to_markdown(b"# Title\n\nBody\n\n## Part", "md") == "## Title\n\nBody\n\n### Part"

    def test_markdown_without_a_top_heading_is_untouched(self):
        assert to_markdown(b"## Part\n\nBody", "md") == "## Part\n\nBody"

    def test_a_hash_comment_inside_a_fence_is_not_a_heading(self):
        text = b"# Title\n\n```sh\n# a comment\nls\n```"
        assert to_markdown(text, "md") == "## Title\n\n```sh\n# a comment\nls\n```"

    def test_json_is_fenced_as_json(self):
        assert to_markdown(b'{"a": 1}', "json") == '```json\n{"a": 1}\n```'

    def test_code_is_fenced_with_its_language(self):
        out = to_markdown(b"def f():\n    return 1\n", "py")
        assert out.startswith("```python\n") and out.endswith("\n```")

    def test_a_log_is_fenced_without_a_language(self):
        assert to_markdown(b"12:00 started\n", "log") == "```\n12:00 started\n```"

    def test_a_fence_inside_the_content_gets_a_longer_fence(self):
        out = to_markdown(b"echo '```'\n", "sh")
        assert out.startswith("````bash\n") and out.endswith("\n````")

    def test_html_keeps_its_headings_lists_and_links_as_markdown(self):
        html = (
            b"<html><body><nav>Home | Blog</nav><article>"
            b"<h1>How the globe icon works</h1>"
            b"<p>The globe appears only when a translated version is published.</p>"
            b"<h2>Two rules</h2>"
            b"<ul><li>Posts with translations show the globe.</li><li>Listing pages never show it.</li></ul>"
            b'<p>See <a href="https://example.com/help">the help page</a>.</p>'
            b"</article><footer>Copyright</footer></body></html>"
        )

        out = to_markdown(html, "html")

        assert out.startswith("## How the globe icon works\n")
        assert "\n### Two rules\n" in out
        assert "* Posts with translations show the globe.\n* Listing pages never show it." in out
        assert "[the help page](https://example.com/help)" in out
        assert "Home | Blog" not in out and "Copyright" not in out

    def test_html_is_reduced_to_its_text(self):
        html = (
            b"<html><head><title>T</title><style>p{}</style></head><body>"
            b"<h1>Heading</h1><p>Paragraph one about workflows.</p>"
            b"<script>var x = 1;</script></body></html>"
        )
        out = to_markdown(html, "html")
        assert "Paragraph one about workflows." in out
        assert "var x" not in out and "p{}" not in out

    def test_windows_line_endings_and_a_bom_are_normalised(self):
        assert to_markdown(b"\xef\xbb\xbf## T\r\n\r\nbody", "md") == "## T\n\nbody"

    def test_binary_bytes_are_refused(self):
        with pytest.raises(UnreadableDocument, match="not text"):
            to_markdown(b"\x00\x01\x02", "py")

    def test_non_utf8_is_refused(self):
        with pytest.raises(UnreadableDocument, match="UTF-8"):
            to_markdown(b"caf\xe9", "md")

    def test_the_floor_applies_to_text_types(self, monkeypatch):
        monkeypatch.setattr(config, "MIN_PARSED_CHARS", 100)
        with pytest.raises(UnreadableDocument, match="below the 100 minimum"):
            to_markdown(b"# short", "md")


class TestTheAllowlist:
    def test_every_default_extension_is_readable(self):
        for extension in config.DEFAULT_SUPPORTED_EXTENSIONS.split(","):
            assert extension in supported_extensions(), extension

    def test_the_default_leaves_xlsx_out(self):
        assert "xlsx" in supported_extensions()
        assert "xlsx" not in config.DEFAULT_SUPPORTED_EXTENSIONS.split(",")

    def test_text_types_and_binary_types_do_not_overlap(self):
        binary = {"pdf", "docx", "xlsx", "csv"}
        assert not (set(TEXT_TYPES) | HTML_TYPES) & binary
        assert is_text_type(".MD") and is_text_type("html") and not is_text_type("pdf")
