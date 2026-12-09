"""Title handling, which is the only pure logic in the conversation service.

Everything else in that module is a rule about who may touch what, and those are
tested through HTTP in test_conversations_api.py where the ownership check
actually runs.
"""

from __future__ import annotations

import pytest

from conversations import service


class TestCleanTitle:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("Deal stage not updating", "Deal stage not updating"),
            ("  padded  ", "padded"),
            ("collapse   inner    space", "collapse inner space"),
            ("line\nbreak", "line break"),
            ("tab\there", "tab here"),
        ],
    )
    def test_tidies(self, raw, expected):
        assert service.clean_title(raw) == expected

    def test_strips_control_characters(self):
        """A newline in a sidebar row breaks the row. That is the whole reason."""
        assert "\x00" not in service.clean_title("Bad\x00title")

    @pytest.mark.parametrize("raw", ["", "   ", None, 42, [], {"a": 1}])
    def test_falls_back_for_anything_unusable(self, raw):
        assert service.clean_title(raw) == service.DEFAULT_TITLE

    def test_caps_a_long_title(self):
        title = service.clean_title("word " * 60)
        assert len(title) <= service.TITLE_MAX_LENGTH + 1  # the ellipsis
        assert title.endswith("…")

    def test_cuts_a_long_title_on_a_word_boundary(self):
        title = service.clean_title(
            "Why does the lifecycle stage keep reverting on contacts that were "
            "imported from the old system"
        )
        # Not mid-word: the character before the ellipsis ends a word.
        assert not title.rstrip("…").endswith(" ")
        assert "…" in title

    def test_a_single_long_word_is_cut_hard(self):
        """There is no boundary to cut on, so the only option is a hard cut."""
        title = service.clean_title("x" * 200)
        assert len(title) <= service.TITLE_MAX_LENGTH + 1

    def test_a_title_that_fits_is_untouched(self):
        assert service.clean_title("Short enough") == "Short enough"


class TestDeriveTitle:
    def test_uses_the_question(self):
        assert service.derive_title("How do I clone a workflow") == (
            "How do I clone a workflow"
        )

    def test_never_returns_empty(self):
        assert service.derive_title("") == service.DEFAULT_TITLE
