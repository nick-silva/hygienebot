"""The clarifying question: when the bot is not sure of the status, the person picks it."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from hygienebot.clock import FixedClock
from hygienebot.datahome.models import EventRow
from hygienebot.runtime import Runtime
from hygienebot.services.flow import CHOOSE, MUTE, REJECT
from hygienebot.services.proposals import ProposalError, ProposalState, StoredProposal
from tests.test_standup import World

pytestmark = pytest.mark.anyio


class UnsureWorld(World):
    """A world whose model is only half sure of an update that says "probably"."""

    def _answer(self, prompt: str) -> object:
        answer = super()._answer(prompt)
        if "probably" in prompt.split("-----")[1] and isinstance(answer, dict):
            for claim in answer["claims"]:
                claim["confidence"] = "medium"
        return answer


@pytest.fixture
def world(demo_runtime: Runtime, clock: FixedClock) -> UnsureWorld:
    return UnsureWorld(demo_runtime, clock)


async def asked(world: World, text: str) -> StoredProposal:
    await world.reader.read("sam", text)
    (stored,) = world.runtime.proposals.in_state(ProposalState.SENT)
    return stored


def buttons(world: World) -> list[tuple[str, str, str]]:
    sent = world.chat.outbox[-1]
    return [
        (action.id, action.label, action.value)
        for part in world.chat.parts[sent.ts]
        for action in part.actions
    ]


async def status(world: World, key: str) -> str:
    return (await world.tracker.get_issue(key)).status


async def test_an_unsure_reading_offers_each_status_the_ticket_can_move_to(
    world: UnsureWorld,
) -> None:
    stored = await asked(world, "probably ATL-20 is done")

    text = world.chat.outbox[-1].text
    assert "You said: “ATL-20 is done”" in text
    assert (
        "Jira says *In Progress*. I think that means *Done*, but I am not sure. "
        "Which status is right?"
    ) in text
    number = str(stored.id)
    # The suggested status comes first. Every button has its own id, as Slack requires.
    assert buttons(world) == [
        (f"{CHOOSE}.0", "Done", f"{number}|Done"),
        (f"{CHOOSE}.1", "In Review", f"{number}|In Review"),
        (REJECT, "None of these", number),
        (MUTE, "Mute", number),
    ]


async def test_picking_another_status_moves_the_ticket_there(world: UnsureWorld) -> None:
    stored = await asked(world, "probably ATL-20 is done")

    said = await world.flow.choose(stored.id, "sam", "In Review")

    assert said == "Done. ATL-20 is now In Review in Jira."
    assert await status(world, "ATL-20") == "In Review"
    after = world.runtime.proposals.get(stored.id)
    assert (after.state, after.proposal.to_value) == (ProposalState.APPLIED, "In Review")
    assert after.note == "Chosen in place of Done."
    assert world.tracker.comments["ATL-20"] == [
        "Moved from In Progress to In Review. Sam accepted this change in Slack, "
        "after writing in standup: “ATL-20 is done”"
    ]
    assert buttons(world) == []
    # The history keeps what was suggested first.
    with world.runtime.sessions() as session:
        accepted = session.scalars(
            select(EventRow).where(EventRow.kind == "proposal.accepted")
        ).one()
    assert (accepted.data["suggested"], accepted.data["chosen"]) == ("Done", "In Review")


async def test_picking_the_suggested_status_is_an_accept(world: UnsureWorld) -> None:
    stored = await asked(world, "probably ATL-20 is done")

    await world.flow.choose(stored.id, "sam", "Done")

    assert await status(world, "ATL-20") == "Done"
    assert world.runtime.proposals.get(stored.id).note is None


async def test_a_status_that_was_not_offered_is_refused(world: UnsureWorld) -> None:
    stored = await asked(world, "probably ATL-20 is done")

    with pytest.raises(ProposalError, match="not one of the statuses"):
        await world.flow.choose(stored.id, "sam", "Cancelled")
    with pytest.raises(ProposalError, match="Only the person who was asked"):
        await world.flow.choose(stored.id, "priya", "In Review")

    assert await status(world, "ATL-20") == "In Progress"
    assert world.runtime.proposals.get(stored.id).state is ProposalState.SENT


async def test_a_sure_reading_is_still_a_yes_or_no(world: UnsureWorld) -> None:
    stored = await asked(world, "ATL-20 is done")

    assert "Move it to *Done*?" in world.chat.outbox[-1].text
    assert [label for _id, label, _value in buttons(world)] == ["Accept", "Reject", "Mute"]
    with pytest.raises(ProposalError, match="not one of the statuses"):
        await world.flow.choose(stored.id, "sam", "In Review")


async def test_a_ticket_with_one_way_to_go_is_a_yes_or_no(world: UnsureWorld) -> None:
    await world.tracker.move_issue("ATL-20", "In Review")

    await asked(world, "probably ATL-20 is done")

    assert "Move it to *Done*?" in world.chat.outbox[-1].text
    assert [label for _id, label, _value in buttons(world)] == ["Accept", "Reject", "Mute"]


async def test_a_second_press_changes_nothing(world: UnsureWorld) -> None:
    stored = await asked(world, "probably ATL-20 is done")
    await world.flow.choose(stored.id, "sam", "In Review")

    said = await world.flow.choose(stored.id, "sam", "Done")

    assert said == "This was already answered (applied)."
    assert await status(world, "ATL-20") == "In Review"
