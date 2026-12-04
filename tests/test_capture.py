"""What people wrote in the standup channel, kept until it has been read."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from hygienebot.clock import FixedClock
from hygienebot.datahome.models import ChannelMessageRow, EventRow
from hygienebot.ports import ChannelMessage
from hygienebot.runtime import Runtime
from hygienebot.services.capture import CaptureService, MessageState

CHANNEL = "standup"
QUIET = timedelta(minutes=5)


def minutes(count: int) -> timedelta:
    return timedelta(minutes=count)


class Channel:
    """Writes messages into one channel, each with its own name."""

    def __init__(self, name: str = CHANNEL) -> None:
        self.name = name
        self._count = 0

    def said(self, author: str, text: str, at: datetime) -> ChannelMessage:
        self._count += 1
        return ChannelMessage(
            channel=self.name, author_id=author, text=text, ts=f"{self.name}-{self._count}", at=at
        )


def edited(message: ChannelMessage, text: str, at: datetime) -> ChannelMessage:
    return ChannelMessage(
        channel=message.channel,
        author_id=message.author_id,
        text=text,
        ts=message.ts,
        at=message.at,
        changed_at=at,
    )


@pytest.fixture
def capture(demo_runtime: Runtime) -> CaptureService:
    return demo_runtime.capture


def states(runtime: Runtime) -> list[tuple[str, str]]:
    with runtime.sessions() as session:
        rows = session.scalars(select(ChannelMessageRow).order_by(ChannelMessageRow.id)).all()
    return [(row.text, row.state) for row in rows]


def test_a_persons_messages_wait_until_they_have_gone_quiet(
    capture: CaptureService, clock: FixedClock
) -> None:
    channel, nine = Channel(), clock.now()
    assert capture.take(channel.said("priya", "Morning.", nine)) == "stored"
    assert capture.take(channel.said("priya", "ATL-12 is done.", nine + minutes(2))) == "stored"

    clock.advance(minutes(6))  # Six minutes after the first, four after the second.
    assert capture.due(CHANNEL, QUIET) == []

    clock.advance(minutes(1))
    (update,) = capture.due(CHANNEL, QUIET)
    assert update.author_id == "priya"
    assert update.text == "Morning.\nATL-12 is done."
    assert len(update.message_ids) == 2
    assert update.last_change == nine + minutes(2)
    assert capture.waiting(CHANNEL) == 2  # Looking is not reading.


def test_each_person_is_read_when_they_themselves_have_gone_quiet(
    capture: CaptureService, clock: FixedClock
) -> None:
    channel, nine = Channel(), clock.now()
    capture.take(channel.said("priya", "ATL-12 is done.", nine))
    capture.take(channel.said("sam", "Still on ATL-14.", nine + minutes(3)))

    clock.advance(minutes(6))
    assert [update.author_id for update in capture.due(CHANNEL, QUIET)] == ["priya"]

    clock.advance(minutes(2))
    assert [update.author_id for update in capture.due(CHANNEL, QUIET)] == ["priya", "sam"]
    assert capture.due(CHANNEL, timedelta(0)) != []
    assert capture.due("another-channel", QUIET) == []


def test_the_same_message_is_stored_once(capture: CaptureService, clock: FixedClock) -> None:
    message = Channel().said("priya", "ATL-12 is done.", clock.now())
    assert capture.take(message) == "stored"
    assert capture.take(message) is None
    assert capture.waiting(CHANNEL) == 1


def test_an_edit_replaces_the_words_and_restarts_the_wait(
    capture: CaptureService, clock: FixedClock, demo_runtime: Runtime
) -> None:
    nine = clock.now()
    message = Channel().said("priya", "ATL-12 is done.", nine)
    capture.take(message)

    assert capture.take(edited(message, "ATL-12 is in review.", nine + minutes(4))) == "changed"

    clock.advance(minutes(6))  # Six minutes after it was written, two after the edit.
    assert capture.due(CHANNEL, QUIET) == []
    clock.advance(minutes(3))
    (update,) = capture.due(CHANNEL, QUIET)
    assert update.text == "ATL-12 is in review."
    assert update.last_change == nine + minutes(4)
    assert states(demo_runtime) == [("ATL-12 is in review.", "waiting")]


def test_an_older_copy_never_replaces_a_newer_edit(
    capture: CaptureService, clock: FixedClock, demo_runtime: Runtime
) -> None:
    nine = clock.now()
    first = Channel().said("priya", "ATL-12 is done.", nine)
    second = edited(first, "ATL-12 is in review.", nine + minutes(2))
    third = edited(first, "ATL-12 is in review, nearly done.", nine + minutes(3))

    # The edit overtakes the message it changes, as it can on a busy connection.
    assert capture.take(third) == "stored"
    assert capture.take(first) is None
    assert capture.take(second) is None
    assert capture.take(third) is None
    assert states(demo_runtime) == [("ATL-12 is in review, nearly done.", "waiting")]


def test_a_deleted_message_is_forgotten_unless_it_was_already_read(
    capture: CaptureService, clock: FixedClock, demo_runtime: Runtime
) -> None:
    channel, nine = Channel(), clock.now()
    kept = channel.said("priya", "ATL-12 is done.", nine)
    gone = channel.said("priya", "Wrong channel, sorry.", nine + minutes(1))
    capture.take(kept)
    capture.take(gone)

    assert capture.remove(CHANNEL, gone.ts) is True
    assert capture.remove(CHANNEL, gone.ts) is False
    assert capture.remove(CHANNEL, "never-seen") is False

    clock.advance(minutes(10))
    (update,) = capture.due(CHANNEL, QUIET)
    assert update.text == "ATL-12 is done."
    capture.settle(update, proposals=1)
    # What was read stays on record until its text expires.
    assert capture.remove(CHANNEL, kept.ts) is False
    assert states(demo_runtime) == [("ATL-12 is done.", "read")]


def test_settling_marks_an_update_read_and_records_it_without_its_words(
    capture: CaptureService, clock: FixedClock, demo_runtime: Runtime
) -> None:
    channel, nine = Channel(), clock.now()
    capture.take(channel.said("priya", "Morning.", nine))
    capture.take(channel.said("priya", "ATL-12 is done.", nine + minutes(1)))
    clock.advance(minutes(10))
    (update,) = capture.due(CHANNEL, QUIET)

    capture.settle(update, proposals=1)

    assert capture.due(CHANNEL, QUIET) == []
    assert capture.waiting(CHANNEL) == 0
    assert [state for _text, state in states(demo_runtime)] == ["read", "read"]
    with demo_runtime.sessions() as session:
        (event,) = session.scalars(select(EventRow).where(EventRow.kind == "standup.read")).all()
    assert (event.actor, event.subject) == ("bot", "priya")
    assert event.data == {"channel": CHANNEL, "messages": 2, "proposals": 1}
    assert "ATL-12" not in json.dumps(event.data)

    # An edit to what was read changes nothing, and is not read again.
    with demo_runtime.sessions() as session:
        ts = session.scalars(select(ChannelMessageRow.ts)).all()[1]
    late = ChannelMessage(
        channel=CHANNEL,
        author_id="priya",
        text="ATL-12 is not done.",
        ts=ts,
        at=nine + minutes(1),
        changed_at=clock.now(),
    )
    assert capture.take(late) is None
    assert capture.due(CHANNEL, timedelta(0)) == []


def test_a_message_edited_while_it_was_being_read_is_read_again(
    capture: CaptureService, clock: FixedClock, demo_runtime: Runtime
) -> None:
    channel, nine = Channel(), clock.now()
    first = channel.said("priya", "Morning.", nine)
    second = channel.said("priya", "ATL-12 is done.", nine + minutes(1))
    capture.take(first)
    capture.take(second)
    clock.advance(minutes(10))
    (update,) = capture.due(CHANNEL, QUIET)

    # The model is still thinking when the author changes their mind.
    capture.take(edited(second, "ATL-12 is in review.", clock.now()))
    capture.settle(update, proposals=1)

    assert states(demo_runtime) == [("Morning.", "read"), ("ATL-12 is in review.", "waiting")]
    clock.advance(minutes(5))
    (again,) = capture.due(CHANNEL, QUIET)
    assert again.text == "ATL-12 is in review."


def test_messages_that_waited_too_long_are_given_up_and_old_text_is_deleted(
    capture: CaptureService, clock: FixedClock, demo_runtime: Runtime
) -> None:
    channel, nine = Channel(), clock.now()
    capture.take(channel.said("priya", "Read in time.", nine))
    clock.advance(minutes(10))
    (update,) = capture.due(CHANNEL, QUIET)
    capture.settle(update, proposals=0)
    capture.take(channel.said("sam", "Never read.", nine + minutes(1)))
    capture.take(channel.said("sam", "Still fresh.", nine + timedelta(days=2)))

    assert capture.skip_older_than(nine + timedelta(days=1)) == 1
    assert capture.skip_older_than(nine + timedelta(days=1)) == 0
    assert states(demo_runtime) == [
        ("Read in time.", "read"),
        ("Never read.", MessageState.SKIPPED.value),
        ("Still fresh.", "waiting"),
    ]
    with demo_runtime.sessions() as session:
        (event,) = session.scalars(select(EventRow).where(EventRow.kind == "standup.skipped"))
    assert event.data == {"messages": 1}

    # Text that is no longer needed goes. Text that still waits never does.
    assert capture.purge(nine + timedelta(days=30)) == 2
    assert states(demo_runtime) == [("Still fresh.", "waiting")]


def test_the_position_moves_only_forward_and_only_when_told(
    capture: CaptureService, clock: FixedClock
) -> None:
    channel, nine = Channel(), clock.now()
    assert capture.position(CHANNEL) is None
    assert capture.oldest_waiting(CHANNEL) is None

    capture.advance(CHANNEL, nine)
    assert capture.position(CHANNEL) == nine

    # A message that arrives live says nothing about the ones that did not.
    capture.take(channel.said("priya", "Later.", nine + minutes(5)))
    capture.take(channel.said("sam", "Earlier, and seen later.", nine + minutes(2)))
    assert capture.position(CHANNEL) == nine
    assert capture.oldest_waiting(CHANNEL) == nine + minutes(2)

    capture.advance(CHANNEL, nine + minutes(5))
    capture.advance(CHANNEL, nine + minutes(1))
    assert capture.position(CHANNEL) == nine + minutes(5)
    assert capture.position("another-channel") is None
