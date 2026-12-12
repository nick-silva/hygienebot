"""Standup notes one person took for the team: who said what, and what becomes of it."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from hygienebot.chatkinds import SLACK
from hygienebot.clock import FixedClock
from hygienebot.detection.drift import FROM_A_COMMAND
from hygienebot.detection.notes import Named, attribute
from hygienebot.ports import ChannelEvent, PortError
from hygienebot.runtime import Runtime
from hygienebot.services.proposals import ProposalState
from hygienebot.services.standup import NOTES, NotesRead, notes_summary
from hygienebot.services.team import Person, Team
from tests.test_standup import World

pytestmark = pytest.mark.anyio

TEAM = [
    Named("Priya Nair", "U0PRIYA1"),
    Named("Sam Lee", "U0SAMLEE"),
    Named("Sam Ortiz", "U0SAMORT"),
]
DM = "D-PRIYA"


@pytest.fixture
def world(demo_runtime: Runtime, clock: FixedClock) -> World:
    return World(demo_runtime, clock)


# --- who said what ---------------------------------------------------------------


def test_a_line_that_starts_with_a_name_is_that_persons() -> None:
    notes = attribute(
        "Standup, Tuesday\n"
        "Priya: ATL-12 is done\n"
        "- **Sam Lee** - ATL-20 is in review\n"
        "priya nair — starting ATL-14 next\n",
        TEAM,
    )

    assert notes.said == {
        "U0PRIYA1": "ATL-12 is done\nstarting ATL-14 next",
        "U0SAMLEE": "ATL-20 is in review",
    }
    assert notes.unknown == ("Standup, Tuesday",)


def test_a_name_alone_heads_the_lines_under_it() -> None:
    notes = attribute(
        "## Priya Nair\n\n- ATL-12 is done\n- waiting on a review\n\n"
        "Sam Lee:\n1. ATL-20 is in review\n\n"
        "Agreed to move the retro.\n",
        TEAM,
    )

    assert notes.said == {
        "U0PRIYA1": "ATL-12 is done\nwaiting on a review",
        "U0SAMLEE": "ATL-20 is in review",
    }
    # A blank line ends a person's lines, so what follows is nobody's.
    assert notes.unknown == ("Agreed to move the retro.",)


def test_a_first_name_two_people_share_names_nobody() -> None:
    notes = attribute("Sam: ATL-20 is done\nPriya: ATL-12 is done", TEAM)

    assert notes.said == {"U0PRIYA1": "ATL-12 is done"}
    assert notes.unknown == ("Sam: ATL-20 is done",)


def test_a_stranger_ends_the_lines_of_the_person_before() -> None:
    notes = attribute(
        "Priya: ATL-12 is done\nand ATL-14 too\nBob: ATL-20 is done\nit went fine\n", TEAM
    )

    # Bob's second line is not put to Priya.
    assert notes.said == {"U0PRIYA1": "ATL-12 is done\nand ATL-14 too"}
    assert notes.unknown == ("Bob: ATL-20 is done", "it went fine")


def test_a_mention_names_a_person_and_a_time_does_not() -> None:
    notes = attribute(
        "<@U0SAMORT>: ATL-20 is done\n@U0PRIYA1 - ATL-12 is done\n\n10:30 demo\n---\n", TEAM
    )

    assert notes.said == {"U0SAMORT": "ATL-20 is done", "U0PRIYA1": "ATL-12 is done"}
    assert notes.unknown == ("10:30 demo",)


def test_notes_that_name_nobody_come_back_whole() -> None:
    notes = attribute("ATL-12 is done\n\nATL-20 is in review", TEAM)

    assert notes.said == {}
    assert notes.unknown == ("ATL-12 is done", "ATL-20 is in review")


# --- reading them ------------------------------------------------------------------


def dm(world: World, author: str, text: str) -> None:
    """Someone writes to the bot itself, and the bot hears it."""
    message = world.chat.post_as(author, DM, text, at=world.clock.now())
    world.reader.heard(ChannelEvent("posted", message, direct=True))


async def test_notes_sent_to_the_bot_are_read_and_answered(world: World) -> None:
    dm(world, "priya", "Sam: ATL-20 is done\nPriya: ATL-12 is in review\nBob: ATL-99 is done")
    assert world.runtime.capture.waiting(NOTES + DM) == 1
    assert world.waiting() == 0  # Not mistaken for something said in the channel.

    await world.tick()
    assert world.chat.outbox == []  # Priya may still be writing.

    world.clock.advance(timedelta(seconds=31))
    await world.tick()

    to_sam, to_priya, reply = world.chat.outbox
    assert to_sam.to_user_id == "sam"
    assert "Standup notes from Priya say you said: “ATL-20 is done”" in to_sam.text
    assert to_priya.to_user_id == "priya"
    assert "Standup notes from Priya say you said: “ATL-12 is in review”" in to_priya.text
    # The person who sent the notes hears how they went, and gets back what was not read.
    assert reply.to_user_id == "priya"
    assert reply.text.startswith("I read your standup notes.")
    assert "- Sam: 1 change to ask about." in reply.text
    assert "- Priya: 1 change to ask about." in reply.text
    assert "- Bob: ATL-99 is done" in reply.text
    assert "like “Priya: ATL-12 is done”" in reply.text
    assert "The people I know: Priya, Sam." in reply.text
    assert world.runtime.capture.waiting(NOTES + DM) == 0

    stored = world.runtime.proposals.in_state(ProposalState.SENT)
    assert [(p.proposal.speaker, p.proposal.noted_by) for p in stored] == [
        ("sam", "priya"),
        ("priya", "priya"),
    ]


async def test_the_ticket_says_the_words_come_from_notes(world: World) -> None:
    await world.reader.read_notes("priya", "Sam: ATL-20 is done")
    (asked,) = world.runtime.proposals.in_state(ProposalState.SENT)

    await world.flow.decide(asked.id, "sam", accept=True)

    assert world.tracker.comments["ATL-20"] == [
        "Moved from In Progress to Done. Sam accepted this change in Slack. "
        "Standup notes from Priya record them saying: “ATL-20 is done”"
    ]


async def test_the_same_claim_in_the_channel_and_in_notes_is_asked_once(world: World) -> None:
    await world.reader.read("sam", "ATL-20 is done")
    read = await world.reader.read_notes("priya", "Sam: ATL-20 is done")

    assert read == NotesRead((("sam", 0),), ())
    assert len(world.chat.outbox) == 1


async def test_notes_wait_when_the_model_is_down_and_nobody_is_asked_twice(world: World) -> None:
    dm(world, "priya", "Sam: ATL-20 is done\nPriya: ATL-12 poison")
    world.clock.advance(timedelta(minutes=1))
    await world.tick()

    # Sam's part was read. Priya's could not be, so the notes stay.
    assert [sent.to_user_id for sent in world.chat.outbox] == ["sam"]
    assert world.runtime.capture.waiting(NOTES + DM) == 1


async def test_a_stranger_cannot_send_notes(world: World) -> None:
    dm(world, "guest", "Sam: ATL-20 is done")
    dm(world, "guest", "Priya: ATL-12 is done")

    assert world.runtime.capture.channels_waiting(NOTES) == []
    assert world.said("guest wrote to the bot but is not on the team list") != []
    assert len(world.lines) == 1  # Said once.


async def test_a_note_taken_back_before_it_is_read_is_forgotten(world: World) -> None:
    message = world.chat.post_as("priya", DM, "Sam: ATL-20 is done", at=world.clock.now())
    world.reader.heard(ChannelEvent("posted", message, direct=True))
    world.reader.heard(ChannelEvent("deleted", replace(message, author_id="", text=""), True))

    world.clock.advance(timedelta(minutes=1))
    await world.tick()

    assert world.chat.outbox == []


async def test_the_reply_failing_does_not_undo_the_reading(world: World) -> None:
    dm(world, "sam", "nothing to report")
    world.clock.advance(timedelta(minutes=1))
    world.chat.sending_down = True
    await world.tick()

    assert world.runtime.capture.waiting(NOTES + DM) == 0
    assert world.said("Could not tell sam how their notes went") != []


# --- what the sender is told ---------------------------------------------------------


def test_what_comes_back_is_safe_in_chat_and_plain_on_the_command_line(
    demo_runtime: Runtime, clock: FixedClock
) -> None:
    team = replace_people(World(demo_runtime, clock))
    read = NotesRead((("priya", 2), ("sam", 0)), tuple(f"<b>line {n}</b>" for n in range(12)))

    in_chat = notes_summary(read, team, chat=SLACK)
    assert "- Priya &amp; Co: 2 changes to ask about." in in_chat
    assert "- Sam: nothing new to ask about." in in_chat
    assert "- &lt;b&gt;line 0&lt;/b&gt;" in in_chat
    assert "<b>" not in in_chat
    assert "- and 2 more." in in_chat

    plain = notes_summary(read, team, chat=None)
    assert plain.startswith("Read the notes.")
    assert "- <b>line 0</b>" in plain

    nobody = notes_summary(NotesRead((), ("ATL-12 is done",)), team, chat=None)
    assert nobody.startswith("I could not tell who said any of this, so I read none of it:")
    assert notes_summary(NotesRead((), ()), team, chat=SLACK) == (
        "There was nothing in the notes to read."
    )


def replace_people(world: World) -> Team:
    people = (
        Person(name="Priya & Co", chat_id="priya", tracker_id="acct-priya"),
        *world.team.people[1:],
    )
    return world.team.model_copy(update={"people": people})


async def test_notes_given_on_the_command_line_name_no_note_taker(world: World) -> None:
    read = await world.reader.read_notes(FROM_A_COMMAND, "Sam: ATL-20 is done")

    assert read.found == 1
    (sent,) = world.chat.outbox
    assert "The standup notes say you said: “ATL-20 is done”" in sent.text


async def test_trouble_reading_notes_is_raised_to_the_caller(world: World) -> None:
    world.model_down = PortError("The model is not running.")

    with pytest.raises(PortError):
        await world.reader.read_notes("priya", "Sam: ATL-20 is done")
