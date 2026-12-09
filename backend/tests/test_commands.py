"""Slash commands, and what they may and may not change."""

from __future__ import annotations

import pytest

from orchestration.commands import (
    COMMAND_NAMES,
    COMMANDS,
    DEFAULT_SOURCE,
    LOCAL_SOURCES,
    ON_REQUEST_SOURCES,
    PLANNER_SOURCES,
    TABLE_SOURCES,
    parse_command,
)
from retrieve.hybrid_retriever import TABLES, HybridRetriever


class TestParsing:
    def test_a_plain_question_reads_the_documents(self):
        assert parse_command("how do I build a workflow") == (
            "how do I build a workflow", "documents"
        )

    def test_comments_reads_the_comments(self):
        assert parse_command("/comments what did the client say") == (
            "what did the client say", "comments"
        )

    def test_the_old_name_still_reads_the_comments(self):
        """`/work` was renamed. A remembered command must not fall through to
        the corpus path and take a question about client work to the planner."""
        assert parse_command("/work what did the client say")[1] == "comments"

    def test_the_command_is_case_insensitive(self):
        assert parse_command("/Comments anything")[1] == "comments"

    def test_surrounding_whitespace_is_ignored(self):
        assert parse_command("  /comments   padded  ") == ("padded", "comments")

    @pytest.mark.parametrize("gap", ["\n", "\t", " "])
    def test_any_whitespace_ends_the_command(self, gap):
        """Split on a space alone, a newline after the command sent a ClickUp
        question down the corpus path, to the planner and the web search."""
        assert parse_command(f"/clickup{gap}what did the client say") == (
            "what did the client say", "clickup"
        )

    def test_a_bare_command_leaves_no_question(self):
        """Which the endpoint turns into a message telling you to ask something."""
        assert parse_command("/comments") == ("", "comments")

    def test_an_unknown_slash_word_stays_part_of_the_question(self):
        """Somebody asking about /api/v2 is asking a normal question, and eating
        the first word would answer something they did not ask."""
        assert parse_command("/api/v2 endpoints for contacts") == (
            "/api/v2 endpoints for contacts", "documents"
        )

    def test_an_unknown_command_is_not_silently_dropped(self):
        assert parse_command("/nonsense hello") == ("/nonsense hello", "documents")

    def test_empty_input_is_survivable(self):
        assert parse_command("") == ("", DEFAULT_SOURCE)
        assert parse_command(None) == ("", DEFAULT_SOURCE)

    def test_a_slash_mid_question_is_untouched(self):
        assert parse_command("what is the on/off toggle") == (
            "what is the on/off toggle", "documents"
        )


class TestSourcesLineUp:
    def test_every_command_names_a_real_table(self):
        """A command that selects a corpus nothing can read would return an
        empty answer and look like the corpus was empty."""
        for command, source in COMMANDS.items():
            assert source in TABLES or source in ON_REQUEST_SOURCES, (
                f"{command} selects unknown source {source!r}"
            )

    def test_an_on_request_source_is_not_a_table(self):
        """`/attachment` opens files on request; a retriever table for it would
        let a plain question read client files nobody asked for."""
        for source in ON_REQUEST_SOURCES:
            assert source not in TABLES

    def test_clickup_reads_the_task_documents(self):
        assert parse_command("/clickup 868j1zcc7 what did the report say") == (
            "868j1zcc7 what did the report say", "clickup"
        )

    def test_attachment_reads_on_request(self):
        assert parse_command("/attachment 868j1zcc7 what is in the sheet") == (
            "868j1zcc7 what is in the sheet", "attachments"
        )
        assert parse_command("/attachments anything")[1] == "attachments"

    def test_the_default_is_a_real_table(self):
        assert DEFAULT_SOURCE in TABLES

    def test_the_table_sources_are_the_local_ones_that_are_retrieved(self):
        assert TABLE_SOURCES == {"comments", "clickup", "notion", "docs"}
        assert all(source in TABLES for source in TABLE_SOURCES)
        assert all(source in COMMAND_NAMES for source in LOCAL_SOURCES)


class TestTableSelection:
    def test_the_two_corpora_map_to_two_tables(self):
        assert TABLES["documents"] == "document_chunks"
        assert TABLES["comments"] == "task_comments"

    def test_an_unknown_table_is_refused(self):
        """The table name is interpolated into SQL because it cannot be a bound
        parameter, so the allowlist is the whole defence."""
        with pytest.raises(ValueError, match="unknown table"):
            HybridRetriever(table="task_comments; DROP TABLE users")

    def test_the_refusal_happens_before_any_connection(self):
        """A bad table must not get as far as opening a database connection."""
        with pytest.raises(ValueError):
            HybridRetriever(table="nope", dsn="postgresql://nobody@127.0.0.1:59999/x")


class TestWhatThePlannerMaySee:
    """PLANNER_SOURCES is what the transcript uses to build the planner's
    history. It is derived from the same registry as the routing, so these
    check the derivation rather than a hand-kept list."""

    def test_the_corpus_is_the_only_source_the_planner_sees(self):
        assert PLANNER_SOURCES == frozenset({DEFAULT_SOURCE})

    def test_no_local_source_is_planner_visible(self):
        assert not (PLANNER_SOURCES & LOCAL_SOURCES)

    def test_every_source_is_exactly_one_of_the_two(self):
        """A source that was neither would be routed to the planner by the
        graph and hidden from it by the transcript, or the reverse."""
        for source in {DEFAULT_SOURCE, *COMMANDS.values()}:
            assert (source in PLANNER_SOURCES) != (source in LOCAL_SOURCES), source
