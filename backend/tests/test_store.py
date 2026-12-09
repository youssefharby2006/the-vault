"""store_markdown has to produce exactly what scrape.py produces.

Everything downstream reads that shape and nothing else: chunk.py runs auto-embed
over the file, and parser.py reads `source_url` out of the front matter to build
every citation on the document.
"""

from __future__ import annotations

from ingestion_pipeline.parser import _front_matter_url
from ingestion_pipeline.document import strip_front_matter
from ingestion_pipeline.store import build_front_matter, flatten_value, store_markdown


class TestFrontMatterSafety:
    """A task title is user input and lands in the header verbatim otherwise."""

    def test_newlines_in_a_value_are_flattened(self):
        assert "\n" not in flatten_value("Report\nwith a newline")

    def test_a_horizontal_rule_in_a_title_cannot_close_the_block(self):
        assert "---" not in flatten_value("Report --- Final")

    def test_a_title_with_a_rule_still_leaves_the_body_readable(self):
        header = build_front_matter(
            "https://app.clickup.com/t/abc", title="Report --- Final"
        )
        document = header + "Body text."
        # Three fences would make strip_front_matter cut in the wrong place and
        # take the body with it.
        assert strip_front_matter(document) == "Body text."

    def test_empty_extras_are_omitted_rather_than_written_blank(self):
        header = build_front_matter("https://x/1", title="", origin=None)
        assert "title:" not in header
        assert "origin:" not in header

    def test_source_url_is_within_the_first_ten_lines(self):
        header = build_front_matter(
            "https://x/1", title="t", origin="clickup", sensitivity="client"
        )
        # parser.py only scans ten lines; past that every chunk loses its citation.
        assert any(
            line.startswith("source_url:") for line in header.splitlines()[:10]
        )


class TestStoreMarkdown:
    def test_the_parser_can_read_the_url_back(self, tmp_path):
        path = store_markdown(
            "clickup_report_868abc_description",
            "# Report\n\nBody.",
            source_url="https://app.clickup.com/t/868abc",
            output_dir=tmp_path,
            title="Report",
        )
        assert _front_matter_url(str(path)) == "https://app.clickup.com/t/868abc"

    def test_the_body_survives_intact(self, tmp_path):
        path = store_markdown(
            "k", "# Heading\n\nParagraph.", source_url="https://x/1", output_dir=tmp_path
        )
        # Trailing newline is deliberate: the file ends with one, the body does
        # not need to carry it.
        assert strip_front_matter(path.read_text()).rstrip("\n") == "# Heading\n\nParagraph."

    def test_an_empty_document_is_refused(self, tmp_path):
        assert store_markdown("k", "   \n  ", source_url="https://x/1", output_dir=tmp_path) is None

    def test_a_document_with_no_source_url_is_refused(self, tmp_path):
        """Without one, parser.py falls back to a local path and every citation
        on the document points at a file on the Mac mini."""
        assert store_markdown("k", "body", source_url="", output_dir=tmp_path) is None

    def test_the_filename_is_the_key(self, tmp_path):
        path = store_markdown("my_key", "body", source_url="https://x/1", output_dir=tmp_path)
        assert path.name == "my_key.md"

    def test_rewriting_replaces_rather_than_appends(self, tmp_path):
        for body in ("first version", "second version"):
            path = store_markdown("k", body, source_url="https://x/1", output_dir=tmp_path)
        text = path.read_text()
        assert "second version" in text and "first version" not in text
