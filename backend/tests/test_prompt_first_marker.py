"""Evidence numbering can start past 1, so several answers share one list."""

from generation.prompt_builder import build_prompt_using_evidence
from LLM.model import Evidence


def test_markers_start_where_asked():
    evidence = [Evidence(source="internal", title="t", url=None, text="a"),
                Evidence(source="internal", title="t", url=None, text="b")]
    user = build_prompt_using_evidence("q", evidence, first_marker=4)[-1].content
    assert "[4]" in user and "[5]" in user and "[1]" not in user


def test_the_default_is_still_one():
    evidence = [Evidence(source="internal", title="t", url=None, text="a")]
    assert "[1]" in build_prompt_using_evidence("q", evidence)[-1].content


def test_explicit_markers_group_a_document_into_one_block():
    """Passages sharing a marker are announced once, with their text together.

    A file read window by window yields a passage per window. Repeating the
    title and URL for each one was most of the prompt, and it is what made the
    answer slow.
    """
    evidence = [
        Evidence(source="internal", title="Report", url="https://x.y/a", text="first"),
        Evidence(source="internal", title="Report", url="https://x.y/a", text="second"),
        Evidence(source="internal", title="Other", url="https://x.y/b", text="third"),
    ]

    user = build_prompt_using_evidence("q", evidence, markers=[1, 1, 2])[-1].content

    assert user.count("URL: https://x.y/a") == 1, "the document is announced once"
    assert "first\n\nsecond" in user, "its passages sit together"
    assert user.count("[1]") == 1 and user.count("[2]") == 1


def test_the_writer_is_told_not_to_add_its_own_reference_list():
    """qwen3 ended an answer with `[1] Internal Google Doc: "..."`, which the
    interface then rendered a second time beside the answer."""
    user = build_prompt_using_evidence("q", [])
    rules = user[0].content.lower()

    assert "do not end the answer with a" in rules
    assert "reference list" in rules and "bibliography" in rules
