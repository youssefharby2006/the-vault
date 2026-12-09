"""The space blocker, and Markdown joining the indexed set (2026-09-15).

Two rules the ingestion guide makes non-negotiable:

  * a space marked "never ingest" is out of scope for its documents, its
    comment threads and its attachment references alike, not only for its
    task descriptions;
  * an upload has exactly one destination, so moving `md` into the indexed set
    must take it out of the reference table in the same move.

No network and no database: these are the pure decision functions.
"""

from __future__ import annotations

import pytest

from clickup import config
from clickup.documents import (
    is_indexed_upload,
    is_referenced_upload,
    list_is_allowed,
    task_is_eligible,
    task_is_in_scope,
)
from clickup.model import Attachment, Task


def task(*, space_id: str = "54026090", list_id: str = "900", **over) -> Task:
    fields = dict(
        id="abc123",
        name="A finished task",
        url="https://app.clickup.com/t/abc123",
        status="Closed",
        status_type="closed",
        list_id=list_id,
        list_name="Work Orders",
        space_id=space_id,
        folder_name="VF",
        date_updated=1789353122717,
        description="A description long enough to be a document on its own.",
    )
    fields.update(over)
    return Task(**fields)


def upload(extension: str) -> Attachment:
    return Attachment(
        id="att1",
        title=f"report.{extension}",
        extension=extension,
        mimetype="",
        size=1024,
        url="https://example.invalid/report",
    )


class TestTheSpaceBlocker:
    def test_a_blocked_space_puts_a_task_out_of_scope(self, monkeypatch):
        monkeypatch.setattr(config, "BLOCKED_SPACE_IDS", frozenset({"54026097"}))
        assert task_is_in_scope(task(space_id="54026097")) is False

    def test_another_space_is_untouched(self, monkeypatch):
        monkeypatch.setattr(config, "BLOCKED_SPACE_IDS", frozenset({"54026097"}))
        assert task_is_in_scope(task(space_id="54026090")) is True

    def test_it_applies_even_when_the_list_is_explicitly_allowed(self, monkeypatch):
        """The HR list cannot be let back in by an allowlist entry."""
        monkeypatch.setattr(config, "BLOCKED_SPACE_IDS", frozenset({"54026097"}))
        monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset({"901113221918"}))
        blocked = task(space_id="54026097", list_id="901113221918")
        assert task_is_in_scope(blocked) is False

    def test_eligibility_refuses_a_blocked_space_and_says_why(self, monkeypatch):
        monkeypatch.setattr(config, "BLOCKED_SPACE_IDS", frozenset({"54026097"}))
        eligible, reason = task_is_eligible(task(space_id="54026097"))
        assert eligible is False
        assert "space" in reason

    def test_the_list_rules_still_apply_on_their_own(self, monkeypatch):
        monkeypatch.setattr(config, "BLOCKED_SPACE_IDS", frozenset())
        monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset({"900"}))
        assert task_is_in_scope(task(list_id="900")) is False
        assert list_is_allowed("900") is False

    def test_a_task_with_no_space_is_judged_on_its_list(self, monkeypatch):
        """The gateway sends `space` as an id-only object; a task that somehow
        arrives without one must not be silently dropped."""
        monkeypatch.setattr(config, "BLOCKED_SPACE_IDS", frozenset({"54026097"}))
        monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset())
        monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset())
        assert task_is_in_scope(task(space_id="")) is True


class TestTheBlockIsOnWithoutBeingAskedFor:
    """The gap this closes: `CLICKUP_BLOCKED_SPACE_IDS` lived in `.env.example`
    and not in the real `.env`, and compose passed `${VAR:-}`, so the variable
    arrived set-and-empty and the block was off. Every poll not given the ids
    by hand was free to read the Operations space: HR records, time off and
    billing. The default now lives in code, where forgetting is not an option.
    """

    OPERATIONS = "54026097"

    @pytest.mark.parametrize("raw", [None, "", "   "])
    def test_operations_is_blocked_when_nothing_configures_it(self, monkeypatch, raw):
        """`None` is unset; `""` is what compose actually passes."""
        if raw is None:
            monkeypatch.delenv("CLICKUP_BLOCKED_SPACE_IDS", raising=False)
        else:
            monkeypatch.setenv("CLICKUP_BLOCKED_SPACE_IDS", raw)
        assert config._ids(
            "CLICKUP_BLOCKED_SPACE_IDS", config.DEFAULT_BLOCKED_SPACE_IDS
        ) == frozenset({self.OPERATIONS})

    def test_a_task_in_operations_is_out_of_scope_by_default(self, monkeypatch):
        monkeypatch.setattr(
            config, "BLOCKED_SPACE_IDS", frozenset({config.DEFAULT_BLOCKED_SPACE_IDS})
        )
        assert not task_is_in_scope(task(space_id=self.OPERATIONS))

    def test_scitecs_operations_is_not_blocked(self, monkeypatch):
        """Section 7 puts its client lists in the ingest column, restricted but
        in. Only the Operations space is forbidden, and the two names are one
        substring apart, which is exactly how the wrong one gets blocked."""
        monkeypatch.setattr(
            config, "BLOCKED_SPACE_IDS", frozenset({config.DEFAULT_BLOCKED_SPACE_IDS})
        )
        assert task_is_in_scope(task(space_id="90113843989"))

    def test_an_explicit_override_still_replaces_the_default(self, monkeypatch):
        monkeypatch.setenv("CLICKUP_BLOCKED_SPACE_IDS", "999")
        got = config._ids("CLICKUP_BLOCKED_SPACE_IDS", config.DEFAULT_BLOCKED_SPACE_IDS)
        assert got == frozenset({"999"})

    def test_none_is_the_deliberate_way_to_switch_it_off(self, monkeypatch):
        monkeypatch.setenv("CLICKUP_BLOCKED_SPACE_IDS", "none")
        assert config._ids(
            "CLICKUP_BLOCKED_SPACE_IDS", config.DEFAULT_BLOCKED_SPACE_IDS
        ) == frozenset()

    def test_a_filter_with_no_default_is_unchanged(self, monkeypatch):
        """The allowlist and the list blocker must still default to off."""
        monkeypatch.delenv("CLICKUP_ALLOWED_LIST_IDS", raising=False)
        assert config._ids("CLICKUP_ALLOWED_LIST_IDS") == frozenset()


class TestMarkdownIsIndexedNotReferenced:
    def test_md_is_in_the_default_indexed_set(self):
        assert "md" in config.DEFAULT_SUPPORTED_EXTENSIONS.split(",")

    def test_an_md_upload_is_indexed(self, monkeypatch):
        monkeypatch.setattr(config, "SUPPORTED_EXTENSIONS", frozenset({"pdf", "txt", "md"}))
        assert is_indexed_upload(upload("md")) is True

    def test_and_therefore_not_referenced(self, monkeypatch):
        """One destination, never both: the reference table must let it go."""
        monkeypatch.setattr(config, "SUPPORTED_EXTENSIONS", frozenset({"pdf", "txt", "md"}))
        assert is_referenced_upload(upload("md")) is False

    def test_a_spreadsheet_is_still_referenced_not_indexed(self, monkeypatch):
        monkeypatch.setattr(config, "SUPPORTED_EXTENSIONS", frozenset({"pdf", "txt", "md"}))
        assert is_indexed_upload(upload("xlsx")) is False
        assert is_referenced_upload(upload("xlsx")) is True

    @pytest.mark.parametrize("extension", ["png", "webm", "odt"])
    def test_an_unreadable_upload_is_neither(self, monkeypatch, extension):
        monkeypatch.setattr(config, "SUPPORTED_EXTENSIONS", frozenset({"pdf", "txt", "md"}))
        assert is_indexed_upload(upload(extension)) is False
        assert is_referenced_upload(upload(extension)) is False
