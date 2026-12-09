"""The ceiling both cleanup sweeps ask before removing anything (FR-25).

Every sweep test that exercises a removal sets the ceiling to 0 to get out of
its way, which is how the two copies of this rule drifted apart unnoticed. It
is tested here on its own, with no database and no source.
"""

from __future__ import annotations

import pytest

from ingestion_pipeline import deletion


def refusal(ready: int, known: int, ceiling: float = 0.05) -> str | None:
    return deletion.refusal(
        ready=ready, known=known, ceiling=ceiling, noun="task", setting="SETTING"
    )


class TestOneRemovalIsAlwaysAllowed:
    """The Notion sweep compared a bare ratio and could never remove a page
    from an index of fewer than twenty. One out of nineteen is 5.3%."""

    @pytest.mark.parametrize("known", [1, 2, 5, 19, 20])
    def test_a_single_removal_passes_at_any_size(self, known):
        assert refusal(1, known) is None

    def test_the_smallest_index_there_is(self):
        assert refusal(1, 1) is None


class TestAWholesaleDeletionIsRefused:
    def test_the_whole_index_at_once(self):
        message = refusal(58, 58)
        assert message is not None
        assert "refusing to remove 58 of 58 task(s)" in message
        assert "5% ceiling (SETTING)" in message

    def test_just_past_the_ceiling(self):
        # 5% of 200 is 10, so 10 is allowed and 11 is not.
        assert refusal(10, 200) is None
        assert refusal(11, 200) is not None

    def test_the_message_names_the_setting_to_change(self):
        message = deletion.refusal(
            ready=9,
            known=10,
            ceiling=0.05,
            noun="page",
            setting="NOTION_MAX_DELETE_FRACTION",
        )
        assert message is not None
        assert "page(s)" in message and "NOTION_MAX_DELETE_FRACTION" in message


class TestTheCeilingCanBeTurnedOff:
    def test_zero_disables_it(self):
        assert refusal(58, 58, ceiling=0.0) is None

    def test_nothing_ready_is_never_a_refusal(self):
        assert refusal(0, 0, ceiling=0.05) is None
