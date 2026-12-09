from generation.prompt_builder import build_prompt_using_evidence
from LLM.model import Evidence


def _evidence() -> list[Evidence]:
    return [
        Evidence(
            source="internal",
            title="Internal guide",
            url="https://example.com/guide",
            text="A reviewed fact.",
        )
    ]


def test_slack_profile_adds_delivery_rules_without_changing_the_question() -> None:
    messages = build_prompt_using_evidence(
        "How should we configure this?",
        _evidence(),
        response_profile="slack",
    )

    system = messages[0].content
    user = messages[-1].content
    assert "final answer for The Vault's Slack app" in system
    assert "3,000-6,000 characters" in system
    assert "3-8 of the strongest distinct sources" in system
    assert "Do not add a Sources section" in system
    assert user.endswith("Question:\nHow should we configure this?")


def test_default_profile_does_not_apply_slack_presentation_rules() -> None:
    messages = build_prompt_using_evidence("Question", _evidence())

    assert "final answer for The Vault's Slack app" not in messages[0].content
