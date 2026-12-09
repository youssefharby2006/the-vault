"""A link in a comment that is not in the comment's flattened text."""

from __future__ import annotations

from clickup.model import Comment

PDF = "https://pdfobject.com/pdf/sample.pdf"


def comment(**overrides):
    payload = {"id": "c1", "comment_text": "look at this", "date": "1700000000000", "user": {"username": "yh"}}
    payload.update(overrides)
    return Comment.parse(payload)


class TestLinksOutsideTheFlattenedText:
    def test_a_bookmark_card_is_surfaced(self):
        """Seen live: ClickUp sends a pasted link as a `bookmark` block whose
        URL is nowhere in `comment_text`."""
        parsed = comment(comment=[
            {"type": "bookmark", "bookmark": {"id": PDF, "service": "", "url": PDF}, "attributes": {"raw": "…"}},
            {"text": "look at this", "attributes": {"block-id": "b"}},
        ])
        assert parsed.text == f"look at this\n{PDF}"

    def test_a_link_applied_to_a_run_of_text_is_surfaced(self):
        parsed = comment(comment=[{"text": "the sheet", "attributes": {"link": "https://docs.google.com/spreadsheets/d/abc"}}])
        assert parsed.text.endswith("\nhttps://docs.google.com/spreadsheets/d/abc")

    def test_a_link_already_in_the_text_is_not_repeated(self):
        parsed = comment(comment_text=f"see {PDF}", comment=[{"type": "bookmark", "bookmark": {"url": PDF}}])
        assert parsed.text == f"see {PDF}"

    def test_a_card_alone_is_still_a_comment(self):
        parsed = comment(comment_text="", comment=[{"type": "bookmark", "bookmark": {"url": PDF}}])
        assert parsed is not None and parsed.text == PDF

    def test_shape_drift_is_ignored_not_fatal(self):
        parsed = comment(comment=[{"type": "bookmark", "bookmark": "not a dict"}, {"attributes": {"link": 42}}, "junk", None])
        assert parsed.text == "look at this"
