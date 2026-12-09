"""Reading the standup channel: one update a person, once they have gone quiet."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from hygienebot.clock import FixedClock
from hygienebot.datahome.models import ChannelMessageRow, EventRow
from hygienebot.detection.drift import Extraction
from hygienebot.fakes import FakeChat, FakeModel, FakeTracker
from hygienebot.ports import (
    ChannelEvent,
    ChannelMessage,
    ChatMember,
    MessagePart,
    ModelPort,
    PortError,
    PromptTooLongError,
    SentMessage,
    TrackerIssue,
    TrackerProject,
)
from hygienebot.runtime import Runtime
from hygienebot.services.flow import ProposalFlow
from hygienebot.services.proposals import ProposalState
from hygienebot.services.standup import KEPT, STILL_READING, StandupReader, span
from hygienebot.services.team import Person, Team

pytestmark = pytest.mark.anyio

CHANNEL = "C-STANDUP"
QUIET = timedelta(minutes=5)
CLAIM = re.compile(r"(ATL-\d+) is (done|in review)")
STATUS = {"done": "Done", "in review": "In Review"}


def minutes(count: int) -> timedelta:
    return timedelta(minutes=count)


class FlakyChat(FakeChat):
    """A chat workspace that can be made to fail, the way a network does."""

    sending_down = False
    updating_down = False
    history_down: PortError | None = None

    async def send_direct_message(
        self, user_id: str, text: str, *, parts: Sequence[MessagePart] = ()
    ) -> SentMessage:
        if self.sending_down:
            raise PortError("Slack could not be reached.")
        return await super().send_direct_message(user_id, text, parts=parts)

    async def update_message(
        self, channel: str, ts: str, text: str, *, parts: Sequence[MessagePart] = ()
    ) -> None:
        if self.updating_down:
            raise PortError("Slack could not be reached.")
        await super().update_message(channel, ts, text, parts=parts)

    async def channel_history(self, channel: str, since: datetime) -> list[ChannelMessage]:
        if self.history_down is not None:
            raise self.history_down
        return await super().channel_history(channel, since)


class World:
    """A two-person team, its tickets, a model that reads plain claims, and the bot."""

    def __init__(self, runtime: Runtime, clock: FixedClock, *, quiet: timedelta = QUIET) -> None:
        self.runtime = runtime
        self.clock = clock
        self.quiet = quiet
        self.chat = FlakyChat(
            "Example",
            [ChatMember("priya", "Priya"), ChatMember("sam", "Sam"), ChatMember("guest", "Guest")],
        )
        self.tracker = FakeTracker(
            projects=[TrackerProject("ATL", "Atlas")],
            issues=[
                TrackerIssue("ATL-12", "Story", "Retry imports", "In Progress", "acct-priya"),
                TrackerIssue("ATL-20", "Bug", "Fix the export", "In Progress", "acct-sam"),
            ],
            workflow={"In Progress": ["In Review", "Done"], "In Review": ["Done"], "Done": []},
        )
        self.team = Team(
            project="ATL",
            channel=CHANNEL,
            owner_chat_id="priya",
            people=(
                Person(name="Priya", chat_id="priya", tracker_id="acct-priya"),
                Person(name="Sam", chat_id="sam", tracker_id="acct-sam"),
            ),
        )
        self.model = FakeModel()
        self.model.script(Extraction, self._answer)
        self.model_down: PortError | None = None
        self.lines: list[str] = []
        self.reader = self.start(self.model)

    def _answer(self, prompt: str) -> object:
        if self.model_down is not None:
            raise self.model_down
        update = prompt.split("-----")[1]
        if "poison" in update:
            raise PortError("The model choked.")
        if "gibberish" in update:
            return {"claims": "none"}
        if "a long story" in update:
            raise PromptTooLongError("The prompt is too long.", "Give the model a larger context.")
        return {
            "claims": [
                {
                    "issue_key": claim[1],
                    "implied_status": STATUS[claim[2]],
                    "quote": claim[0],
                    "confidence": "high",
                }
                for claim in CLAIM.finditer(update)
            ]
        }

    def start(self, model: ModelPort | None) -> StandupReader:
        """Start the bot, as for the first time or after it was off."""
        self.flow = ProposalFlow(
            self.runtime.proposals,
            self.chat,
            self.tracker,
            self.runtime.mutes,
            name_of=self.team.name_of,
        )
        return StandupReader(
            self.team,
            self.runtime.capture,
            self.runtime.proposals,
            self.flow,
            self.tracker,
            model,
            self.clock,
            quiet=self.quiet,
            report=self.lines.append,
        )

    def write(self, author: str, text: str, *, channel: str = CHANNEL) -> ChannelMessage:
        """Someone writes in a channel while the bot is not listening."""
        return self.chat.post_as(author, channel, text, at=self.clock.now())

    def say(self, author: str, text: str, *, channel: str = CHANNEL) -> ChannelMessage:
        """Someone writes in a channel, and the bot hears it."""
        message = self.write(author, text, channel=channel)
        self.reader.heard(ChannelEvent("posted", message))
        return message

    def reword(self, message: ChannelMessage, text: str) -> ChannelMessage:
        """The author edits a message. The channel's history shows the new words."""
        changed = replace(message, text=text, changed_at=self.clock.now())
        self.chat.channel_messages[self.chat.channel_messages.index(message)] = changed
        return changed

    async def tick(self) -> None:
        await self.reader.tick(self.chat)

    def waiting(self) -> int:
        return self.runtime.capture.waiting(CHANNEL)

    def kept(self) -> list[tuple[str, str]]:
        with self.runtime.sessions() as session:
            rows = session.scalars(select(ChannelMessageRow).order_by(ChannelMessageRow.id)).all()
        return [(row.text, row.state) for row in rows]

    def said(self, start: str) -> list[str]:
        return [line for line in self.lines if line.startswith(start)]


@pytest.fixture
def world(demo_runtime: Runtime, clock: FixedClock) -> World:
    return World(demo_runtime, clock)


async def test_an_update_is_read_once_its_author_has_gone_quiet(
    world: World, clock: FixedClock
) -> None:
    world.say("priya", "Morning all.")
    clock.advance(minutes(1))
    world.say("priya", "ATL-12 is done and merged.")
    await world.tick()
    assert world.chat.outbox == []  # Too soon: she may still be writing.
    assert world.model.prompts == []
    assert world.lines[0] == (
        "priya wrote in the standup channel. It is read once they have been quiet for 5 minutes."
    )

    clock.advance(minutes(5))
    await world.tick()

    (message,) = world.chat.outbox
    assert message.to_user_id == "priya"
    assert "ATL-12 is done" in message.text
    assert "Move it to *Done*?" in message.text
    # Both messages went to the model together, as one update.
    (prompt,) = world.model.prompts
    assert "Morning all.\nATL-12 is done and merged." in prompt
    assert "Update from priya in the standup channel, 2 messages." in world.lines
    assert "ATL-12: In Progress -> Done. Asked priya by direct message." in world.lines
    assert world.kept() == [("Morning all.", "read"), ("ATL-12 is done and merged.", "read")]
    with world.runtime.sessions() as session:
        (event,) = session.scalars(select(EventRow).where(EventRow.kind == "standup.read")).all()
    assert event.data == {"channel": CHANNEL, "messages": 2, "proposals": 1}

    clock.advance(minutes(30))
    await world.tick()
    assert len(world.chat.outbox) == 1  # Read once, asked once.
    assert len(world.model.prompts) == 1


async def test_each_person_is_asked_about_their_own_update(world: World, clock: FixedClock) -> None:
    world.say("priya", "ATL-12 is done.")
    clock.advance(minutes(3))
    world.say("sam", "ATL-20 is in review.")
    clock.advance(minutes(3))
    await world.tick()
    assert [sent.to_user_id for sent in world.chat.outbox] == ["priya"]

    clock.advance(minutes(3))
    await world.tick()
    assert [sent.to_user_id for sent in world.chat.outbox] == ["priya", "sam"]
    assert "Move it to *In Review*?" in world.chat.outbox[1].text
    assert "Update from sam in the standup channel, 1 message." in world.lines


async def test_everything_one_update_raises_for_a_person_comes_in_one_message(
    world: World, clock: FixedClock
) -> None:
    world.tracker.issues["ATL-14"] = TrackerIssue(
        "ATL-14", "Bug", "Fix the dates", "In Progress", "acct-priya"
    )
    world.say("priya", "ATL-12 is done, and ATL-14 is in review.")
    clock.advance(minutes(6))
    await world.tick()

    (message,) = world.chat.outbox
    assert message.to_user_id == "priya"
    assert message.text.startswith("2 suggestions from standup.")
    assert "Move it to *Done*?" in message.text
    assert "Move it to *In Review*?" in message.text
    assert len(world.chat.buttons[message.ts]) == 6
    assert world.said("ATL-") == [
        "ATL-12: In Progress -> Done. Asked priya by direct message.",
        "ATL-14: In Progress -> In Review. Asked priya by direct message.",
    ]


async def test_an_unassigned_ticket_goes_to_the_owner_with_the_speakers_name(
    world: World, clock: FixedClock
) -> None:
    world.tracker.issues["ATL-30"] = TrackerIssue(
        "ATL-30", "Task", "Tidy the docs", "In Progress", None
    )
    world.say("sam", "ATL-20 is done, and ATL-30 is done too.")
    clock.advance(minutes(6))
    await world.tick()

    to_sam, to_priya = world.chat.outbox
    assert (to_sam.to_user_id, to_priya.to_user_id) == ("sam", "priya")
    assert "You said: “ATL-20 is done”" in to_sam.text
    assert "ATL-30" not in to_sam.text
    assert "Sam said: “ATL-30 is done”" in to_priya.text


async def test_an_update_that_says_nothing_new_is_read_and_left_at_that(
    world: World, clock: FixedClock
) -> None:
    world.say("sam", "Still on the export bug, nothing to report.")
    clock.advance(minutes(6))
    await world.tick()
    assert world.chat.outbox == []
    assert world.waiting() == 0
    assert world.said("Nothing to ask about") != []


async def test_the_words_as_edited_are_the_words_that_are_read(
    world: World, clock: FixedClock
) -> None:
    first = world.say("priya", "ATL-12 is done.")
    clock.advance(minutes(2))
    world.reader.heard(ChannelEvent("edited", world.reword(first, "ATL-12 is in review.")))

    clock.advance(minutes(4))  # Six minutes after she wrote it, four after the edit.
    await world.tick()
    assert world.chat.outbox == []

    clock.advance(minutes(1))
    await world.tick()
    (message,) = world.chat.outbox
    assert "Move it to *In Review*?" in message.text
    assert "is done" not in world.model.prompts[0]


async def test_a_message_deleted_before_it_was_read_is_never_read(
    world: World, clock: FixedClock
) -> None:
    message = world.say("priya", "ATL-12 is done.")
    world.chat.channel_messages.remove(message)
    world.reader.heard(ChannelEvent("deleted", replace(message, author_id="", text="")))

    clock.advance(minutes(10))
    await world.tick()
    assert world.kept() == []
    assert world.model.prompts == []
    assert world.chat.outbox == []


async def test_someone_who_is_not_on_the_team_list_is_not_kept(
    world: World, clock: FixedClock
) -> None:
    world.say("guest", "I heard ATL-12 is done.")
    world.say("guest", "And ATL-20 is done too.")
    clock.advance(minutes(10))
    await world.tick()

    assert world.kept() == []
    assert world.chat.outbox == []
    assert world.model.prompts == []
    # Said once for the person, not for every message.
    assert len(world.said("guest wrote in the standup channel but is not on the team list")) == 1


async def test_another_channel_is_not_listened_to(world: World, clock: FixedClock) -> None:
    world.say("priya", "ATL-12 is done.", channel="C-RANDOM")
    clock.advance(minutes(10))
    await world.tick()
    assert world.kept() == []
    assert world.chat.outbox == []


async def test_a_first_start_reads_nothing_written_before_it(
    world: World, clock: FixedClock
) -> None:
    world.write("priya", "ATL-12 is done.")
    clock.advance(minutes(30))
    await world.tick()
    assert world.lines == [
        "Following the standup channel from now. Nothing written earlier is read."
    ]

    clock.advance(minutes(30))
    await world.tick()
    assert world.kept() == []
    assert world.chat.outbox == []


async def test_what_was_written_while_the_bot_was_off_is_read_when_it_starts(
    world: World, clock: FixedClock
) -> None:
    await world.tick()  # The first start. The bot follows the channel from here.
    clock.advance(minutes(20))
    world.write("priya", "ATL-12 is done.")  # The bot is off.
    world.write("guest", "Nice one!")
    clock.advance(minutes(40))

    restarted = world.start(world.model)
    await restarted.tick(world.chat)

    assert "Caught up on 1 message(s) the bot had not seen." in world.lines
    (message,) = world.chat.outbox
    assert message.to_user_id == "priya"
    assert world.kept() == [("ATL-12 is done.", "read")]

    # Starting once more finds nothing new, and asks nobody again.
    await world.start(world.model).tick(world.chat)
    assert len(world.chat.outbox) == 1
    assert len(world.said("Caught up")) == 1


async def test_a_message_missed_while_listening_is_found_by_the_next_sweep(
    world: World, clock: FixedClock
) -> None:
    await world.tick()
    clock.advance(minutes(1))
    world.write("priya", "ATL-12 is done.")  # The connection dropped it.

    clock.advance(minutes(10))
    await world.tick()
    assert world.kept() == []  # The history was compared a moment ago. Not yet again.

    clock.advance(minutes(5))
    await world.tick()
    assert [sent.to_user_id for sent in world.chat.outbox] == ["priya"]


async def test_a_missed_message_is_found_even_after_a_later_one_arrived(
    world: World, clock: FixedClock
) -> None:
    await world.tick()
    clock.advance(minutes(1))
    world.write("priya", "ATL-12 is done.")  # The connection dropped this one,
    clock.advance(minutes(1))
    world.say("sam", "ATL-20 is done.")  # and delivered the next.

    clock.advance(minutes(14))
    await world.tick()
    assert sorted(sent.to_user_id for sent in world.chat.outbox) == ["priya", "sam"]


async def test_an_edit_made_while_the_bot_was_off_is_what_gets_read(
    world: World, clock: FixedClock
) -> None:
    await world.tick()
    message = world.say("priya", "ATL-12 is done.")
    clock.advance(minutes(2))
    world.reword(message, "ATL-12 is in review.")  # The bot is off and hears nothing.
    clock.advance(minutes(10))

    await world.start(world.model).tick(world.chat)

    (sent,) = world.chat.outbox
    assert "Move it to *In Review*?" in sent.text
    assert world.kept() == [("ATL-12 is in review.", "read")]


async def test_a_model_that_cannot_be_asked_holds_the_update_until_it_can(
    world: World, clock: FixedClock
) -> None:
    world.model_down = PortError("The graphics card is busy.", "Wait for the other job to end.")
    world.say("priya", "ATL-12 is done.")
    clock.advance(minutes(6))
    await world.tick()

    assert world.lines[-3:] == [
        "Held up. The graphics card is busy.",
        "Fix: Wait for the other job to end.",
        KEPT,
    ]
    assert world.kept() == [("ATL-12 is done.", "waiting")]
    assert world.chat.outbox == []
    assert len(world.model.prompts) == 1

    await world.tick()  # Too soon to try again.
    assert len(world.model.prompts) == 1

    clock.advance(minutes(1))
    await world.tick()  # The second try, a minute later. Still busy.
    assert len(world.model.prompts) == 2
    assert len(world.said("Held up.")) == 1  # Said once, not on every try.

    clock.advance(minutes(4))
    await world.tick()  # The wait is longer after each failure.
    assert len(world.model.prompts) == 2

    world.model_down = None
    clock.advance(minutes(1))
    await world.tick()
    assert [sent.to_user_id for sent in world.chat.outbox] == ["priya"]
    assert world.lines[-1] == "Working again."
    assert world.kept() == [("ATL-12 is done.", "read")]


async def test_a_new_problem_is_said_even_while_waiting_on_an_old_one(
    world: World, clock: FixedClock
) -> None:
    world.model_down = PortError("The graphics card is busy.")
    world.say("priya", "ATL-12 is done.")
    clock.advance(minutes(6))
    await world.tick()
    world.model_down = PortError("The model server is not running.", "Start it.")
    clock.advance(minutes(1))
    await world.tick()
    assert world.said("Held up.") == [
        "Held up. The graphics card is busy.",
        "Held up. The model server is not running.",
    ]
    assert world.said("Fix:") == ["Fix: Start it."]


async def test_one_update_that_cannot_be_read_does_not_hold_up_the_others(
    world: World, clock: FixedClock
) -> None:
    world.say("priya", "poison, and ATL-12 is done.")
    clock.advance(minutes(1))
    world.say("sam", "ATL-20 is done.")
    clock.advance(minutes(6))
    await world.tick()

    assert [sent.to_user_id for sent in world.chat.outbox] == ["sam"]
    assert world.kept() == [("poison, and ATL-12 is done.", "waiting"), ("ATL-20 is done.", "read")]
    assert "Held up. The model choked." in world.lines


async def test_an_update_the_model_cannot_answer_is_dropped_and_said_so(
    world: World, clock: FixedClock
) -> None:
    world.say("priya", "gibberish about ATL-12.")
    clock.advance(minutes(1))
    world.say("sam", "ATL-20 is done.")
    clock.advance(minutes(6))
    await world.tick()

    # Priya's update was asked about twice, then dropped. Sam's was read as usual.
    assert [sent.to_user_id for sent in world.chat.outbox] == ["sam"]
    retried = [prompt for prompt in world.model.prompts if "could not be used" in prompt]
    assert len(world.model.prompts) == 3
    assert len(retried) == 1
    assert "gibberish" in retried[0]
    assert world.said("Not read.") == [
        "Not read. The model was asked twice, and both times 1 field(s) did not match Extraction."
    ]
    assert not world.said("Nothing to ask about")  # Dropped is not the same as nothing found.
    assert not world.said("Held up.")
    assert world.kept() == [("gibberish about ATL-12.", "read"), ("ATL-20 is done.", "read")]

    clock.advance(minutes(30))
    await world.tick()
    assert len(world.model.prompts) == 3  # A dropped update is not read again.


async def test_an_update_too_long_for_the_model_is_dropped_with_the_fix(
    world: World, clock: FixedClock
) -> None:
    world.say("priya", "ATL-12 is done, and here is a long story about it.")
    clock.advance(minutes(6))
    await world.tick()

    assert len(world.model.prompts) == 1  # The same prompt would not fit a second time either.
    assert world.lines[-2:] == [
        "Not read. The prompt is too long.",
        "Fix: Give the model a larger context.",
    ]
    assert world.chat.outbox == []
    assert not world.said("Held up.")
    assert world.kept() == [("ATL-12 is done, and here is a long story about it.", "read")]


async def test_a_question_that_could_not_be_sent_is_sent_later(
    world: World, clock: FixedClock
) -> None:
    world.chat.sending_down = True
    world.say("priya", "ATL-12 is done.")
    clock.advance(minutes(6))
    await world.tick()

    assert "ATL-12: In Progress -> Done. Not sent yet: Slack could not be reached." in world.lines
    assert world.waiting() == 0  # The update was read. Only the question is still owed.
    (pending,) = world.runtime.proposals.in_state(ProposalState.PENDING)
    assert world.chat.outbox == []

    world.chat.sending_down = False
    await world.tick()
    assert world.chat.outbox == []  # Whoever found it may still be sending it.

    clock.advance(minutes(2))
    await world.tick()
    (message,) = world.chat.outbox
    assert message.to_user_id == "priya"
    assert world.runtime.proposals.get(pending.id).state is ProposalState.SENT
    assert len(world.model.prompts) == 1  # The update was not read a second time.
    assert world.lines[-1] == "ATL-12: In Progress -> Done. Asked priya by direct message."


async def test_questions_that_waited_for_slack_go_out_together(
    world: World, clock: FixedClock
) -> None:
    world.tracker.issues["ATL-14"] = TrackerIssue(
        "ATL-14", "Bug", "Fix the dates", "In Progress", "acct-priya"
    )
    world.chat.sending_down = True
    world.say("priya", "ATL-12 is done, and ATL-14 is in review.")
    clock.advance(minutes(6))
    await world.tick()
    assert world.said("ATL-") == [
        "ATL-12: In Progress -> Done. Not sent yet: Slack could not be reached.",
        "ATL-14: In Progress -> In Review. Not sent yet: Slack could not be reached.",
    ]

    world.chat.sending_down = False
    clock.advance(minutes(2))
    await world.tick()
    (message,) = world.chat.outbox
    assert message.text.startswith("2 suggestions from standup.")
    assert len(world.runtime.proposals.in_state(ProposalState.SENT)) == 2


async def test_a_question_that_still_cannot_be_sent_is_tried_again_later(
    world: World, clock: FixedClock
) -> None:
    world.chat.sending_down = True
    world.say("priya", "ATL-12 is done.")
    clock.advance(minutes(6))
    await world.tick()
    clock.advance(minutes(2))
    await world.tick()
    assert world.lines[-2:] == ["Questions held up. Slack could not be reached.", STILL_READING]
    assert STILL_READING.endswith("for up to 3 days.")

    world.chat.sending_down = False
    clock.advance(minutes(1))
    await world.tick()
    assert len(world.chat.outbox) == 1
    assert world.lines[-1] == "Questions are no longer held up."


async def test_a_question_that_cannot_be_sent_does_not_stop_reading(
    world: World, clock: FixedClock
) -> None:
    # Priya has left the workspace, so nothing can be sent to her any more.
    world.say("priya", "ATL-12 is done.")
    del world.chat.members["priya"]
    clock.advance(minutes(6))
    await world.tick()
    clock.advance(minutes(2))
    await world.tick()
    assert world.said("Questions held up.") == [
        "Questions held up. No member with id 'priya' in this workspace."
    ]

    # Sam's update is read and asked about all the same, at once and every time after.
    world.say("sam", "ATL-20 is done.")
    clock.advance(minutes(6))
    await world.tick()
    assert [sent.to_user_id for sent in world.chat.outbox] == ["sam"]
    assert world.waiting() == 0
    assert not world.said("Held up.")
    assert len(world.said("Questions held up.")) == 1  # Said once, not on every try.


async def test_a_question_nobody_could_be_sent_for_three_days_is_given_up(
    world: World, clock: FixedClock
) -> None:
    world.chat.sending_down = True
    world.say("priya", "ATL-12 is done.")
    clock.advance(minutes(6))
    await world.tick()
    (pending,) = world.runtime.proposals.in_state(ProposalState.PENDING)

    clock.advance(timedelta(days=2, hours=23))
    await world.tick()
    assert world.runtime.proposals.get(pending.id).state is ProposalState.PENDING

    clock.advance(timedelta(hours=2))
    await world.tick()
    after = world.runtime.proposals.get(pending.id)
    assert after.state is ProposalState.UNSENT
    assert after.note == "Could not be sent within 3 days."
    assert world.lines[-2:] == [
        "ATL-12: In Progress -> Done. Not sent within 3 days, so I gave up on it. "
        "Nothing was changed.",
        "Questions are no longer held up.",
    ]
    # It is not sent once Slack is back, and the same change is not raised again.
    world.chat.sending_down = False
    clock.advance(minutes(20))
    await world.tick()
    assert world.chat.outbox == []
    assert await world.reader.read("priya", "ATL-12 is done.") == 0


async def test_a_channel_the_bot_cannot_read_is_reported_with_its_fix(
    world: World, clock: FixedClock
) -> None:
    await world.tick()
    world.chat.history_down = PortError(
        "The bot is not in the standup channel.", "In that channel, type /invite."
    )
    world.say("priya", "ATL-12 is done.")
    clock.advance(minutes(20))
    await world.tick()
    assert world.lines[-3:] == [
        "Held up. The bot is not in the standup channel.",
        "Fix: In that channel, type /invite.",
        KEPT,
    ]
    assert world.kept() == [("ATL-12 is done.", "waiting")]

    world.chat.history_down = None
    clock.advance(minutes(1))
    await world.tick()
    assert len(world.chat.outbox) == 1


async def test_a_message_nobody_could_read_for_three_days_is_given_up(
    world: World, clock: FixedClock
) -> None:
    world.model_down = PortError("The model is away.")
    world.say("priya", "ATL-12 is done.")
    clock.advance(timedelta(days=3, minutes=1))
    await world.tick()

    assert "Gave up on 1 message(s) that waited more than 3 days to be read." in world.lines
    assert world.kept() == [("ATL-12 is done.", "skipped")]
    assert world.model.prompts == []
    assert world.chat.outbox == []


async def test_the_words_are_deleted_after_ninety_days_and_the_proposal_stays(
    world: World, clock: FixedClock
) -> None:
    world.say("priya", "ATL-12 is done.")
    clock.advance(minutes(6))
    await world.tick()
    assert world.kept() == [("ATL-12 is done.", "read")]

    clock.advance(timedelta(days=89))
    await world.tick()
    assert world.kept() == [("ATL-12 is done.", "read")]

    clock.advance(timedelta(days=2))
    await world.tick()
    assert world.kept() == []
    # The question went unanswered and closed long ago. Its quote is kept with it.
    (asked,) = world.runtime.proposals.in_state(ProposalState.EXPIRED)
    assert asked.proposal.evidence == "ATL-12 is done"


async def test_a_question_nobody_answers_closes_after_five_working_days(
    world: World, clock: FixedClock
) -> None:
    world.say("priya", "ATL-12 is done.")
    clock.advance(minutes(6))
    await world.tick()  # Asked on Monday at 09:06.
    (asked,) = world.runtime.proposals.in_state(ProposalState.SENT)

    clock.advance(timedelta(days=6, hours=23, minutes=58))  # Monday 09:04, a week on
    await world.tick()
    assert world.runtime.proposals.get(asked.id).state is ProposalState.SENT

    clock.advance(minutes(15))  # The next look, after the question's time ran out
    await world.tick()
    assert world.runtime.proposals.get(asked.id).state is ProposalState.EXPIRED
    assert (
        "ATL-12: In Progress -> Done. No answer within 5 working days, so the question "
        "is closed and nothing was changed."
    ) in world.lines
    (edit,) = world.chat.edits
    assert "No answer within 5 working days" in edit[2]
    assert world.tracker.issues["ATL-12"].status == "In Progress"


async def test_a_question_closes_even_when_its_message_cannot_be_updated(
    world: World, clock: FixedClock
) -> None:
    world.say("priya", "ATL-12 is done.")
    clock.advance(minutes(6))
    await world.tick()
    world.chat.updating_down = True

    clock.advance(timedelta(days=7, minutes=15))
    await world.tick()

    (closed,) = world.runtime.proposals.in_state(ProposalState.EXPIRED)
    assert world.chat.edits == []
    assert world.said("Questions held up.") == ["Questions held up. Slack could not be reached."]
    assert not world.said("Held up.")  # Reading was never in trouble.
    # Once Slack answers again the bot carries on, and closes nothing twice.
    world.chat.updating_down = False
    clock.advance(minutes(1))
    await world.tick()
    assert world.lines[-1] == "Questions are no longer held up."
    assert world.chat.edits == []
    assert world.runtime.proposals.get(closed.id).state is ProposalState.EXPIRED


async def test_a_muted_ticket_is_not_asked_about_until_it_is_unmuted(
    world: World, clock: FixedClock
) -> None:
    flow = world.flow
    world.say("priya", "ATL-12 is in review.")
    clock.advance(minutes(6))
    await world.tick()
    (first,) = world.runtime.proposals.in_state(ProposalState.SENT)
    await flow.mute(first.id, "priya")

    world.say("priya", "ATL-12 is done.")
    clock.advance(minutes(6))
    await world.tick()
    assert world.lines[-1] == "ATL-12: In Progress -> Done. Not sent: priya muted this ticket."
    assert len(world.chat.outbox) == 1
    assert world.waiting() == 0

    # Unmuted, the first question is open again and the second is asked at last.
    await flow.unmute(first.id, "priya")
    assert world.runtime.proposals.get(first.id).state is ProposalState.SENT
    clock.advance(minutes(2))
    await world.tick()
    assert world.lines[-1] == "ATL-12: In Progress -> Done. Asked priya by direct message."
    assert len(world.chat.outbox) == 2


async def test_an_update_can_be_read_by_hand(world: World) -> None:
    assert await world.reader.read("priya", "ATL-12 is done.") == 1
    assert [sent.to_user_id for sent in world.chat.outbox] == ["priya"]

    assert await world.reader.read("priya", "ATL-12 is done.") == 0
    assert world.lines[-1] == "ATL-12: In Progress -> Done. Not sent: this was asked before."

    assert await world.reader.read("sam", "Nothing new today.") == 0
    assert world.lines[-1].startswith("Nothing to ask about")

    asked = len(world.model.prompts)
    assert await world.reader.read("guest", "ATL-20 is done.") == 0
    assert world.lines[-1] == "guest is not on the team list, so there is nothing to compare."
    assert len(world.model.prompts) == asked
    assert len(world.chat.outbox) == 1


async def test_reading_without_a_model_says_how_to_connect_one(
    world: World, clock: FixedClock
) -> None:
    reader = world.start(None)
    with pytest.raises(PortError, match="No usable model is connected") as caught:
        await reader.read("priya", "ATL-12 is done.")
    assert caught.value.fix is not None
    assert "hygienebot connect llm" in caught.value.fix

    # Listening without a model keeps what is written, for when there is one.
    reader.heard(ChannelEvent("posted", world.write("priya", "ATL-12 is done.")))
    clock.advance(minutes(6))
    await reader.tick(world.chat)
    assert "Held up. No usable model is connected." in world.lines
    assert world.kept() == [("ATL-12 is done.", "waiting")]

    clock.advance(minutes(1))
    await world.start(world.model).tick(world.chat)
    assert [sent.to_user_id for sent in world.chat.outbox] == ["priya"]


async def test_with_no_quiet_period_an_update_is_read_at_once(
    demo_runtime: Runtime, clock: FixedClock
) -> None:
    world = World(demo_runtime, clock, quiet=timedelta(0))
    world.say("priya", "ATL-12 is done.")
    assert world.lines == ["priya wrote in the standup channel."]
    await world.tick()
    assert len(world.chat.outbox) == 1


def test_a_length_of_time_in_words() -> None:
    assert span(timedelta(minutes=5)) == "5 minutes"
    assert span(timedelta(seconds=60)) == "1 minute"
    assert span(timedelta(seconds=90)) == "90 seconds"
    assert span(timedelta(seconds=1)) == "1 second"
    assert span(timedelta(0)) == "0 seconds"
