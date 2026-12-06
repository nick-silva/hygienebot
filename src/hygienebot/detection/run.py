"""Running the detector over a scenario: its world as stand-ins, the model real or scripted."""

from __future__ import annotations

from collections.abc import Callable

from hygienebot.demo import build_demo_world
from hygienebot.detection.drift import Proposal, Statement, detect_status_drift
from hygienebot.ports import ModelPort, PortError
from hygienebot.scenarios.schema import Scenario


async def detect_in_scenario(
    scenario: Scenario,
    model: ModelPort,
    *,
    on_dropped: Callable[[Statement, PortError], None] | None = None,
) -> list[Proposal]:
    """What the bot would propose for this scenario's standup, with this model."""
    world = build_demo_world(scenario)
    statements = [
        Statement(author_id=message.author_id, text=message.text)
        for message in world.chat.channel_messages
    ]
    return await detect_status_drift(
        statements,
        world.tracker,
        model,
        project=scenario.tracker.project.key,
        owner_id=scenario.viewer.id,
        on_dropped=on_dropped,
    )
