"""Demo mode: the bot running on a built-in sample team, with no credentials.

The chat workspace, the tracker and the model are in-memory stand-ins loaded
from a scenario file. Nothing leaves the machine, and the data directory is
temporary.
"""

from __future__ import annotations

from dataclasses import dataclass

from hygienebot.clock import Clock
from hygienebot.config import Settings
from hygienebot.fakes import FakeChat, FakeModel, FakeTracker
from hygienebot.ports import ChatMember, TrackerIssue, TrackerProject
from hygienebot.runtime import Runtime, open_runtime
from hygienebot.scenarios import Scenario, get_builtin
from hygienebot.services.connections import ConnectionView

DEFAULT_SCENARIO = "standup-done-not-moved"

HELLO = (
    "Hello from Hygiene Bot. All three connections work: chat, tracker and model. "
    "This is demo mode, so they are built-in stand-ins and nothing has left this machine."
)


@dataclass
class DemoState:
    scenario: Scenario
    chat: FakeChat
    tracker: FakeTracker
    model: FakeModel


def build_demo_world(scenario: Scenario) -> DemoState:
    """Load a scenario into fresh stand-ins: its people, its tickets and what was said."""
    chat = FakeChat(
        workspace=scenario.team.workspace,
        members=[ChatMember(id=member.id, name=member.name) for member in scenario.team.members],
    )
    for message in scenario.chat.messages:
        chat.post_as(message.author, scenario.team.channel, message.text)

    project = scenario.tracker.project
    tracker = FakeTracker(
        projects=[TrackerProject(key=project.key, name=project.name)],
        issues=[
            TrackerIssue(
                key=issue.key,
                type=issue.type,
                summary=issue.summary,
                status=issue.status,
                assignee_id=issue.assignee,
            )
            for issue in scenario.tracker.issues
        ],
        workflow=scenario.tracker.workflow,
    )
    return DemoState(scenario=scenario, chat=chat, tracker=tracker, model=FakeModel())


def open_demo_runtime(
    settings: Settings,
    scenario_id: str = DEFAULT_SCENARIO,
    *,
    clock: Clock | None = None,
) -> Runtime:
    state = build_demo_world(get_builtin(scenario_id))
    runtime = open_runtime(
        settings,
        clock=clock,
        connectors={"slack": state.chat, "jira": state.tracker, "llm": state.model},
    )
    runtime.demo = state
    return runtime


async def start_demo(runtime: Runtime) -> list[ConnectionView]:
    """Check every connection, then say hello to the person watching."""
    views = await runtime.connections.check_all(actor="demo")
    if runtime.demo is not None and runtime.connections.all_required_ok():
        await runtime.demo.chat.send_direct_message(runtime.demo.scenario.viewer.id, HELLO)
    return views
