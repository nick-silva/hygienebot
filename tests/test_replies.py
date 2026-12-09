"""The note a person writes with a Reject: read, and answered with the question it asks for."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest

from hygienebot.clock import FixedClock
from hygienebot.ports import PortError
from hygienebot.runtime import Runtime
from hygienebot.services.proposals import ProposalState, StoredProposal
from hygienebot.services.standup import REPLY
from hygienebot.web.app import activity_view
from tests.test_standup import World

pytestmark = pytest.mark.anyio

ABOUT = re.compile(r"answer to a question about (ATL-\d+)\.")
WANTED = re.compile(r"move it to (In Review|Done)")


class ReplyWorld(World):
    """A world whose model also understands a note such as "move it to In Review"."""

    def _answer(self, prompt: str) -> object:
        about = ABOUT.search(prompt)
        if about is None:
            return super()._answer(prompt)
        if self.model_down is not None:
            raise self.model_down
        wanted = WANTED.search(prompt.split("-----")[1])
        if wanted is None:
            return {"claims": []}
        return {
            "claims": [
                {
                    "issue_key": about[1],
                    "implied_status": wanted[1],
                    "quote": wanted[0],
                    "confidence": "medium",
                }
            ]
        }


@pytest.fixture
def world(demo_runtime: Runtime, clock: FixedClock) -> ReplyWorld:
    return ReplyWorld(demo_runtime, clock)


async def asked(world: World, speaker: str, text: str) -> StoredProposal:
    """The person says something in standup and is asked about it."""
    await world.reader.read(speaker, text)
    return world.runtime.proposals.in_state(ProposalState.SENT)[-1]


def waiting(world: World) -> list[str]:
    return world.runtime.capture.channels_waiting(REPLY)


async def test_a_note_that_names_another_status_is_answered_with_a_question(
    world: ReplyWorld,
) -> None:
    first = await asked(world, "sam", "ATL-20 is done")
    await world.flow.decide(first.id, "sam", accept=False, note="Not yet, move it to In Review")

    await world.tick()

    again = world.chat.outbox[-1]
    assert again.to_user_id == "sam"
    assert "Your note said: “move it to In Review”" in again.text
    assert "Jira says *In Progress*. Move it to *In Review*?" in again.text
    (second,) = world.runtime.proposals.in_state(ProposalState.SENT)
    assert second.proposal.follows == first.id
    assert world.said("Note from sam with their Reject on ATL-20.") != []
    assert waiting(world) == []

    # It is one question. Later rounds do not ask it again.
    sent = len(world.chat.outbox)
    await world.tick()
    assert len(world.chat.outbox) == sent

    await world.flow.decide(second.id, "sam", accept=True)
    assert world.tracker.comments["ATL-20"] == [
        "Moved from In Progress to In Review. Sam accepted this change in Slack, "
        "after writing to the bot: “move it to In Review”"
    ]


async def test_a_note_counts_even_when_the_same_change_was_turned_down_before(
    world: ReplyWorld,
) -> None:
    review = await asked(world, "sam", "ATL-20 is in review")
    await world.flow.decide(review.id, "sam", accept=False)
    # Said again in standup, it is not asked again.
    assert await world.reader.read("sam", "ATL-20 is in review") == 0

    done = await asked(world, "sam", "ATL-20 is done")
    await world.flow.decide(done.id, "sam", accept=False, note="move it to In Review")
    await world.tick()

    (again,) = world.runtime.proposals.in_state(ProposalState.SENT)
    assert (again.proposal.to_value, again.proposal.follows) == ("In Review", done.id)


async def test_a_note_with_no_other_status_asks_nothing(world: ReplyWorld) -> None:
    first = await asked(world, "sam", "ATL-20 is done")
    sent = len(world.chat.outbox)
    await world.flow.decide(first.id, "sam", accept=False, note="No, move it to Done later")

    await world.tick()

    # Done is the very change that was turned down.
    assert len(world.chat.outbox) == sent
    assert world.said("The note on ATL-20 names no other status to ask about.") != []
    assert waiting(world) == []


async def test_a_reject_without_a_note_is_not_read(world: ReplyWorld) -> None:
    first = await asked(world, "sam", "ATL-20 is done")
    prompts = len(world.model.prompts)
    await world.flow.decide(first.id, "sam", accept=False)

    await world.tick()

    assert len(world.model.prompts) == prompts
    assert waiting(world) == []


async def test_a_change_already_being_asked_about_is_not_asked_twice(world: ReplyWorld) -> None:
    await world.reader.read("sam", "ATL-20 is in review")
    done = await asked(world, "sam", "ATL-20 is done")
    sent = len(world.chat.outbox)
    await world.flow.decide(done.id, "sam", accept=False, note="move it to In Review")

    await world.tick()

    assert len(world.chat.outbox) == sent
    assert world.said("ATL-20: In Progress -> In Review. Not sent: this is being asked") != []


async def test_a_note_waits_while_the_model_is_down(world: ReplyWorld, clock: FixedClock) -> None:
    first = await asked(world, "sam", "ATL-20 is done")
    sent = len(world.chat.outbox)
    await world.flow.decide(first.id, "sam", accept=False, note="move it to In Review")
    world.model_down = PortError("The model is not running.")

    await world.tick()
    assert len(world.chat.outbox) == sent
    assert waiting(world) == [f"{REPLY}{first.id}"]

    world.model_down = None
    clock.advance(timedelta(minutes=2))
    await world.tick()
    assert len(world.chat.outbox) == sent + 1


async def test_a_note_is_read_against_its_own_ticket_only(world: ReplyWorld) -> None:
    first = await asked(world, "sam", "ATL-20 is done")
    await world.flow.decide(
        first.id, "sam", accept=False, note="ATL-12 is the done one. move it to In Review"
    )

    await world.tick()

    prompt = world.model.prompts[-1]
    assert "answer to a question about ATL-20." in prompt
    assert "- ATL-12:" not in prompt
    (again,) = world.runtime.proposals.in_state(ProposalState.SENT)
    assert again.proposal.issue == "ATL-20"


async def test_the_activity_page_says_the_words_come_from_a_note(world: ReplyWorld) -> None:
    first = await asked(world, "sam", "ATL-20 is done")
    await world.flow.decide(first.id, "sam", accept=False, note="move it to In Review")
    await world.tick()

    newest = world.runtime.activity.recent()[0]
    view = activity_view(newest, world.team.name_of)
    assert view.source == "From the note they wrote when they rejected an earlier suggestion."
