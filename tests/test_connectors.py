from __future__ import annotations

import pytest
from pydantic import BaseModel, ValidationError

from hygienebot.connectors import (
    Capability,
    Category,
    ConnectorRegistry,
    HealthStatus,
    default_registry,
)
from hygienebot.connectors.probes import ModelProbe
from hygienebot.connectors.registry import UnknownConnectorError
from hygienebot.connectors.specs import JIRA_SPEC, SLACK_SPEC, JiraConfig, LlmConfig
from hygienebot.fakes import FakeChat, FakeModel, FakeTracker
from hygienebot.ports import (
    ChatMember,
    ModelOutputError,
    PortError,
    TrackerIssue,
    TrackerProject,
)

pytestmark = pytest.mark.anyio


# --- declarations -----------------------------------------------------------


def test_a_chat_system_the_tracker_and_a_model_are_required_and_nothing_else_is() -> None:
    registry = default_registry()

    assert [spec.kind for spec in registry.required()] == ["slack", "discord", "jira", "llm"]
    assert [spec.kind for spec in registry.specs()] == ["slack", "discord", "jira", "llm"]
    assert {spec.category for spec in registry.specs()} == {
        Category.CHAT,
        Category.TRACKER,
        Category.MODEL,
    }


def test_each_connector_says_what_it_provides_and_unlocks() -> None:
    registry = default_registry()

    assert [s.kind for s in registry.providers_of(Capability.CHAT_DIRECT_MESSAGE)] == [
        "slack",
        "discord",
    ]
    assert [s.kind for s in registry.providers_of(Capability.TRACKER_WRITE)] == ["jira"]
    assert [s.kind for s in registry.providers_of(Capability.MODEL_STRUCTURED_OUTPUT)] == ["llm"]
    for spec in registry.specs():
        assert spec.unlocks.endswith(".")
        assert spec.auth_methods


def test_registry_rejects_duplicates_and_unknown_kinds() -> None:
    registry = ConnectorRegistry([SLACK_SPEC])

    with pytest.raises(ValueError, match="already registered"):
        registry.register(SLACK_SPEC)
    with pytest.raises(UnknownConnectorError):
        registry.get("carrier-pigeon")


def test_secrets_can_come_from_the_environment() -> None:
    bot_token = SLACK_SPEC.secret_fields[0]

    assert bot_token.env_var("slack") == "HYGIENEBOT_SLACK_BOT_TOKEN"
    assert bot_token.store_name("slack") == "slack.bot_token"
    assert JIRA_SPEC.secret_fields[0].env_var("jira") == "HYGIENEBOT_JIRA_API_TOKEN"


def test_config_models_describe_their_own_form_and_reject_unknown_fields() -> None:
    schema = JiraConfig.model_json_schema()

    assert schema["properties"]["site_url"]["title"] == "Site address"
    assert set(schema["required"]) == {"site_url", "email"}
    assert LlmConfig(model="some-model").provider == "ollama"
    with pytest.raises(ValidationError):
        JiraConfig.model_validate(
            {"site_url": "https://team.example.com", "email": "bot@example.com", "extra": 1}
        )


# --- chat stand-in ----------------------------------------------------------


def _chat(**options: object) -> FakeChat:
    members = [ChatMember(id="priya", name="Priya"), ChatMember(id="sam", name="Sam")]
    return FakeChat("Example Workspace", members, **options)  # type: ignore[arg-type]


async def test_chat_stand_in_records_what_the_bot_sends() -> None:
    chat = _chat()

    sent = await chat.send_direct_message("priya", "Hello")

    assert chat.outbox == [sent]
    assert sent.to_user_id == "priya"
    with pytest.raises(PortError, match="No member"):
        await chat.send_direct_message("nobody", "Hello")


async def test_chat_check_reports_identity_or_the_missing_permission() -> None:
    healthy = await _chat().check()
    assert healthy.status is HealthStatus.OK
    assert "Example Workspace" in healthy.summary

    broken = await _chat(missing_scopes=["im:write"]).check()
    assert broken.status is HealthStatus.FAILING
    assert "im:write" in broken.summary
    assert broken.fix is not None
    assert "im:write" in broken.fix


async def test_chat_messages_are_posted_as_members() -> None:
    chat = _chat()

    first = chat.post_as("sam", "standup", "Still on it.")
    second = chat.post_as("priya", "standup", "Done.")

    assert [m.author_id for m in chat.channel_messages] == ["sam", "priya"]
    assert first.ts < second.ts
    with pytest.raises(PortError):
        chat.post_as("nobody", "standup", "Hi")


# --- tracker stand-in -------------------------------------------------------


def _tracker(**options: object) -> FakeTracker:
    return FakeTracker(
        projects=[TrackerProject("ATL", "Atlas")],
        issues=[
            TrackerIssue("ATL-1", "Story", "First", "In Progress", "priya"),
            TrackerIssue("ATL-2", "Bug", "Second", "To Do", "sam"),
            TrackerIssue("ATL-3", "Story", "Third", "In Progress", None),
        ],
        workflow={"To Do": ["In Progress"], "In Progress": ["Done", "To Do"], "Done": []},
        **options,  # type: ignore[arg-type]
    )


async def test_tracker_reads_issues_and_filters_them() -> None:
    tracker = _tracker()

    assert (await tracker.get_issue("ATL-2")).summary == "Second"
    assert [i.key for i in await tracker.search(status="In Progress")] == ["ATL-1", "ATL-3"]
    assert [i.key for i in await tracker.search(assignee_id="sam")] == ["ATL-2"]
    assert [i.key for i in await tracker.search(project="ATL")] == ["ATL-1", "ATL-2", "ATL-3"]
    assert await tracker.search(project="ZZZ") == []
    with pytest.raises(PortError, match="ATL-99"):
        await tracker.get_issue("ATL-99")


async def test_tracker_can_leave_out_finished_issues() -> None:
    tracker = FakeTracker(
        projects=[TrackerProject("ATL", "Atlas")],
        issues=[
            TrackerIssue("ATL-1", "Story", "First", "In Progress", "priya"),
            TrackerIssue("ATL-2", "Story", "Second", "Done", "priya"),
            TrackerIssue("ATL-3", "Story", "Third", "Closed", "priya"),
        ],
        workflow={"In Progress": ["Done"], "Done": [], "Closed": []},
        done_statuses=("Done", "Closed"),
    )

    everything = await tracker.search(assignee_id="priya")
    assert [issue.key for issue in everything] == ["ATL-1", "ATL-2", "ATL-3"]
    unfinished = await tracker.search(assignee_id="priya", exclude_done=True)
    assert [issue.key for issue in unfinished] == ["ATL-1"]

    await tracker.move_issue("ATL-1", "Done")
    assert await tracker.search(assignee_id="priya", exclude_done=True) == []
    assert FakeTracker().done_statuses == {"Done"}


async def test_tracker_offers_only_the_moves_its_workflow_allows() -> None:
    tracker = _tracker()

    assert await tracker.transitions("ATL-1") == ["Done", "To Do"]
    assert await tracker.transitions("ATL-2") == ["In Progress"]


async def test_tracker_check_reports_login_or_an_expired_token() -> None:
    healthy = await _tracker().check()
    assert healthy.status is HealthStatus.OK
    assert "1 project(s)" in healthy.summary

    expired = await _tracker(token_expired=True).check()
    assert expired.status is HealthStatus.FAILING
    assert expired.fix is not None
    assert "new API token" in expired.fix


# --- model stand-in ---------------------------------------------------------


class Verdict(BaseModel):
    issue: str
    done: bool


async def test_model_check_makes_a_structured_call() -> None:
    model = FakeModel()

    health = await model.check()

    assert health.status is HealthStatus.OK
    assert len(model.prompts) == 1


async def test_model_check_fails_when_output_is_not_structured() -> None:
    health = await FakeModel(structured_output=False).check()

    assert health.status is HealthStatus.FAILING
    assert health.fix is not None
    assert "structured" in health.fix


async def test_model_check_fails_on_a_wrong_answer() -> None:
    model = FakeModel()
    model.script(ModelProbe, lambda _prompt: {"answer": 5, "status": "ready"})

    health = await model.check()

    assert health.status is HealthStatus.FAILING
    assert "wrong answer" in health.summary


async def test_scripted_answers_are_validated_like_real_replies() -> None:
    model = FakeModel()
    model.script(Verdict, lambda _prompt: {"issue": "ATL-1", "done": True})
    assert await model.complete("is it done?", Verdict) == Verdict(issue="ATL-1", done=True)

    model.script(Verdict, lambda _prompt: {"issue": "ATL-1"})
    with pytest.raises(ModelOutputError, match="did not match Verdict"):
        await model.complete("is it done?", Verdict)


async def test_an_unscripted_schema_is_an_error_not_a_guess() -> None:
    class Unscripted(BaseModel):
        value: int

    with pytest.raises(ModelOutputError, match="no scripted answer"):
        await FakeModel().complete("anything", Unscripted)
