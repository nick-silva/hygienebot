"""Asking a ticket's owner, and acting on the answer."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import replace

import pytest

from hygienebot.detection import Proposal
from hygienebot.fakes import FakeChat, FakeTracker
from hygienebot.ports import ChatMember, MessagePart, PortError, TrackerIssue, TrackerProject
from hygienebot.runtime import Runtime
from hygienebot.services import flow as flow_module
from hygienebot.services.flow import (
    ACCEPT,
    LONGEST_NOTE,
    LONGEST_QUOTE,
    MUTE,
    REJECT,
    REJECT_NOTE,
    UNMUTE,
    ProposalFlow,
)
from hygienebot.services.proposals import ProposalError, ProposalState, StoredProposal
from hygienebot.services.team import Person, Team

pytestmark = pytest.mark.anyio

DONE = Proposal(
    "ATL-12", "status_drift", "priya", "status", "In Progress", "Done", "ATL-12 is <done>", "high"
)
REVIEW = Proposal(
    "ATL-14", "status_drift", "priya", "status", "In Progress", "In Review",
    "ATL-14 is in review", "high", speaker="priya",
)  # fmt: skip
# A ticket nobody is assigned goes to the project owner, whoever spoke about it.
UNOWNED = Proposal(
    "ATL-30", "status_drift", "priya", "status", "In Progress", "Done", "ATL-30 is done", "high",
    speaker="sam",
)  # fmt: skip
OPEN = "Move it to"


class World:
    def __init__(self, runtime: Runtime) -> None:
        self.chat = FakeChat("Example", [ChatMember("priya", "Priya"), ChatMember("sam", "Sam")])
        self.tracker = FakeTracker(
            projects=[TrackerProject("ATL", "Atlas")],
            issues=[
                TrackerIssue("ATL-12", "Story", "Retry & resume imports", "In Progress", "priya"),
                TrackerIssue("ATL-14", "Bug", "Fix the dates", "In Progress", "priya"),
                TrackerIssue("ATL-30", "Task", "Tidy the docs", "In Progress", None),
            ],
            workflow={"In Progress": ["In Review", "Done"], "In Review": ["Done"], "Done": []},
        )
        self.proposals = runtime.proposals
        self.mutes = runtime.mutes
        self.flow = ProposalFlow(
            runtime.proposals,
            self.chat,
            self.tracker,
            runtime.mutes,
            name_of={"priya": "Priya Nair", "sam": "Sam Lee"}.get,
        )

    def record(self, proposal: Proposal) -> StoredProposal:
        stored = self.proposals.record(proposal)
        assert stored is not None
        return stored

    async def asked(self, proposal: Proposal = DONE) -> StoredProposal:
        (after,) = await self.asked_together(proposal)
        return after

    async def asked_together(self, *proposals: Proposal) -> list[StoredProposal]:
        after, problem = await self.flow.send([self.record(proposal) for proposal in proposals])
        assert problem is None
        return after

    def shown(self, ts: str) -> Sequence[MessagePart]:
        """A message as it reads now, part by part."""
        return self.chat.parts[ts]


async def test_the_owner_is_asked_with_the_quote_and_two_buttons(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()

    assert sent.state is ProposalState.SENT
    (message,) = world.chat.outbox
    assert message.to_user_id == "priya"
    assert "*ATL-12* Retry &amp; resume imports" in message.text
    assert "ATL-12 is &lt;done&gt;" in message.text  # What a person wrote is shown as text.
    assert "Jira says *In Progress*. Move it to *Done*?" in message.text
    buttons = world.chat.buttons[message.ts]
    assert [(b.id, b.label, b.value) for b in buttons] == [
        (ACCEPT, "Accept", str(sent.id)),
        (REJECT, "Reject", str(sent.id)),
        (MUTE, "Mute", str(sent.id)),
    ]
    assert sent.message_ts == f"{message.channel}/{message.ts}"


async def test_accept_moves_the_ticket_and_says_so(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()

    outcome = await world.flow.decide(sent.id, "priya", accept=True)

    assert outcome == "Done. ATL-12 is now Done in Jira."
    assert world.tracker.issues["ATL-12"].status == "Done"
    assert world.proposals.get(sent.id).state is ProposalState.APPLIED
    # The ticket says who agreed to the move, and on what words.
    assert world.tracker.comments == {
        "ATL-12": [
            "Moved from In Progress to Done. Priya Nair accepted this change in Slack, "
            "after writing in standup: \u201cATL-12 is <done>\u201d"
        ]
    }
    # The buttons go the moment Accept is pressed, before Jira has answered.
    (_, _, at_once), (channel, ts, text) = world.chat.edits
    assert at_once == "*ATL-12*: In Progress → Done\nAccepted. Moving ATL-12 in Jira now."
    assert (channel, ts) == ("dm-priya", world.chat.outbox[0].ts)
    assert text == "*ATL-12*: In Progress → Done\nDone. ATL-12 is now Done in Jira."
    assert world.chat.buttons == {}  # The buttons are gone once it is answered.

    # A second press, from a message drawn before the first landed, changes
    # nothing in Jira. The message is shown as it is now.
    assert "already answered" in await world.flow.decide(sent.id, "priya", accept=True)
    assert len(world.tracker.comments["ATL-12"]) == 1
    assert [edit[2] for edit in world.chat.edits] == [at_once, text, text]


async def test_a_move_without_its_comment_still_counts_as_done(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(demo_runtime)
    sent = await world.asked()

    async def refuse(_key: str, _text: str) -> None:
        raise PortError("The bot account is not allowed to do that in Jira.")

    monkeypatch.setattr(world.tracker, "add_comment", refuse)
    outcome = await world.flow.decide(sent.id, "priya", accept=True)

    assert outcome == (
        "Done. ATL-12 is now Done in Jira. I could not add my comment to the ticket."
    )
    assert world.tracker.issues["ATL-12"].status == "Done"
    after = world.proposals.get(sent.id)
    assert after.state is ProposalState.APPLIED
    assert after.note == (
        "The comment was not added. The bot account is not allowed to do that in Jira."
    )


async def test_someone_without_a_name_on_the_team_list_is_not_named(
    demo_runtime: Runtime,
) -> None:
    world = World(demo_runtime)
    world.flow = ProposalFlow(world.proposals, world.chat, world.tracker, world.mutes)
    sent = await world.asked()
    await world.flow.decide(sent.id, "priya", accept=True)
    (written,) = world.tracker.comments["ATL-12"]
    assert written.startswith(
        "Moved from In Progress to Done. The person who was asked accepted this change"
    )


async def test_reject_changes_nothing_and_is_never_asked_again(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()

    outcome = await world.flow.decide(sent.id, "priya", accept=False)

    assert "won't ask" in outcome
    assert world.tracker.issues["ATL-12"].status == "In Progress"
    assert world.tracker.comments == {}
    assert world.proposals.get(sent.id).state is ProposalState.REJECTED
    assert world.proposals.record(DONE) is None


async def test_reject_asks_for_a_note_and_keeps_what_was_written(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()

    assert await world.flow.ask_why(sent.id, "priya", "trigger-1") is None

    ((trigger, form),) = world.chat.forms
    assert (trigger, form.id, form.value) == ("trigger-1", REJECT_NOTE, str(sent.id))
    assert form.text == "*ATL-12*: In Progress → Done"
    # Nothing is decided until the form is sent. Closing it leaves the question open.
    assert world.proposals.get(sent.id).state is ProposalState.SENT
    assert len(world.chat.buttons[world.chat.outbox[0].ts]) == 3

    outcome = await world.flow.decide(
        sent.id, "priya", accept=False, note="  Still with <QA>,\n until Friday. "
    )
    assert outcome == (
        "Left as it is. I won't ask about moving ATL-12 to Done again. "
        "Your note: “Still with <QA>, until Friday.”"
    )
    after = world.proposals.get(sent.id)
    assert after.state is ProposalState.REJECTED
    assert after.note == "Still with <QA>, until Friday."
    # The message shows the note as text, whatever it holds.
    assert world.chat.edits[0][2].endswith("Your note: “Still with &lt;QA&gt;, until Friday.”")
    assert world.tracker.issues["ATL-12"].status == "In Progress"
    assert world.tracker.comments == {}


async def test_a_reject_without_a_note_reads_as_before(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()
    await world.flow.ask_why(sent.id, "priya", "trigger-1")
    outcome = await world.flow.decide(sent.id, "priya", accept=False, note="   ")
    assert outcome == "Left as it is. I won't ask about moving ATL-12 to Done again."
    assert world.proposals.get(sent.id).note is None

    # A long note is cut to what the form allows.
    other = await world.asked(REVIEW)
    await world.flow.decide(other.id, "priya", accept=False, note="x" * (LONGEST_NOTE + 50))
    assert world.proposals.get(other.id).note == "x" * LONGEST_NOTE


async def test_a_reject_counts_when_the_form_cannot_be_shown(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()

    # The stand-in refuses a form without a trigger, as Slack does one that came too late.
    outcome = await world.flow.ask_why(sent.id, "priya", "")

    assert outcome == "Left as it is. I won't ask about moving ATL-12 to Done again."
    assert world.proposals.get(sent.id).state is ProposalState.REJECTED
    assert world.chat.forms == []


async def test_a_reject_on_an_answered_question_opens_no_form(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()
    await world.flow.decide(sent.id, "priya", accept=True)

    assert "already answered" in (await world.flow.ask_why(sent.id, "priya", "trigger-1") or "")
    assert world.chat.forms == []
    with pytest.raises(ProposalError, match="Only the person who was asked"):
        await world.flow.ask_why(sent.id, "sam", "trigger-2")


async def test_an_unanswered_question_closes_and_loses_its_buttons(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()
    message = world.chat.outbox[0]

    closed, problem = await world.flow.expire([sent])

    assert [stored.id for stored in closed] == [sent.id]
    assert problem is None
    assert world.proposals.get(sent.id).state is ProposalState.EXPIRED
    assert world.tracker.issues["ATL-12"].status == "In Progress"
    assert world.tracker.comments == {}
    assert message.ts not in world.chat.buttons
    channel, ts, text = world.chat.edits[0]
    assert (channel, ts) == ("dm-priya", message.ts)
    assert text == (
        "*ATL-12*: In Progress → Done\n"
        "No answer within 5 working days, so I left it as it is. "
        "I won't ask about moving ATL-12 to Done again."
    )
    assert world.proposals.record(DONE) is None


async def test_a_press_after_the_question_closed_changes_nothing(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()
    # The question closed, but Slack could not be told, so the buttons stayed.
    world.proposals.move(sent.id, ProposalState.EXPIRED, actor="bot")

    outcome = await world.flow.decide(sent.id, "priya", accept=True)

    assert outcome.startswith("No answer within 5 working days, so I left it as it is.")
    assert world.tracker.issues["ATL-12"].status == "In Progress"
    assert world.proposals.get(sent.id).state is ProposalState.EXPIRED
    assert world.chat.outbox[0].ts not in world.chat.buttons
    assert len(world.chat.edits) == 1


async def test_a_question_answered_first_does_not_expire(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()
    await world.flow.decide(sent.id, "priya", accept=False)

    assert await world.flow.expire([sent]) == ([], None)

    assert world.proposals.get(sent.id).state is ProposalState.REJECTED
    assert len(world.chat.edits) == 1


async def test_only_the_person_asked_can_answer(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()
    with pytest.raises(ProposalError, match="Only the person who was asked"):
        await world.flow.decide(sent.id, "sam", accept=True)
    assert world.tracker.issues["ATL-12"].status == "In Progress"
    assert world.proposals.get(sent.id).state is ProposalState.SENT


async def test_a_ticket_that_moved_by_itself_is_not_asked_about(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    await world.tracker.move_issue("ATL-12", "Done")
    stored = world.proposals.record(DONE)
    assert stored is not None
    (after,), problem = await world.flow.send([stored])
    assert after.state is ProposalState.RESOLVED
    assert problem is None
    assert world.chat.outbox == []


async def test_a_ticket_that_moved_while_the_question_waited_is_left_alone(
    demo_runtime: Runtime,
) -> None:
    world = World(demo_runtime)
    sent = await world.asked()
    await world.tracker.move_issue("ATL-12", "In Review")

    outcome = await world.flow.decide(sent.id, "priya", accept=True)

    assert outcome == "ATL-12 is already In Review, so I changed nothing."
    assert world.tracker.issues["ATL-12"].status == "In Review"
    assert world.proposals.get(sent.id).state is ProposalState.RESOLVED


async def test_a_move_the_tracker_refuses_is_reported_as_failed(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()
    world.tracker.workflow["In Progress"] = ("In Review",)

    outcome = await world.flow.decide(sent.id, "priya", accept=True)

    assert outcome.startswith("I could not move ATL-12.")
    assert world.proposals.get(sent.id).state is ProposalState.FAILED


async def test_accept_takes_the_buttons_away_before_the_tracker_answers(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(demo_runtime)
    sent = await world.asked()
    move = world.tracker.move_issue
    seen: list[tuple[str, bool]] = []

    async def slow_move(key: str, to_status: str) -> None:
        ts = world.chat.outbox[0].ts
        seen.append((world.shown(ts)[0].text, ts in world.chat.buttons))
        await move(key, to_status)

    monkeypatch.setattr(world.tracker, "move_issue", slow_move)
    await world.flow.decide(sent.id, "priya", accept=True)

    assert seen == [("*ATL-12*: In Progress → Done\nAccepted. Moving ATL-12 in Jira now.", False)]

    # Slack being down for that first update does not stop the change.
    other = await world.asked(REVIEW)

    async def unreachable(*_args: object, **_kwargs: object) -> None:
        raise PortError("Slack could not be reached.")

    monkeypatch.setattr(world.chat, "update_message", unreachable)
    outcome = await world.flow.decide(other.id, "priya", accept=True)
    assert outcome.startswith("Done. ATL-14 is now In Review in Jira. The message in Slack")
    assert world.tracker.issues["ATL-14"].status == "In Review"


# --- muting a ticket --------------------------------------------------------------

REVIEW_12 = replace(DONE, to_value="In Review", evidence="ATL-12 is in review")


async def test_mute_sets_every_open_question_about_the_ticket_aside(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    done, other = await world.asked_together(DONE, REVIEW)
    review = await world.asked(REVIEW_12)  # The same ticket, in a second message.
    one, two = world.chat.outbox

    outcome = await world.flow.mute(done.id, "priya")

    assert outcome == "Muted. I won't ask you about ATL-12 until you unmute it."
    assert world.mutes.has("priya", "ATL-12")
    assert world.proposals.get(done.id).state is ProposalState.MUTED
    assert world.proposals.get(review.id).state is ProposalState.MUTED
    assert world.proposals.get(other.id).state is ProposalState.SENT  # Another ticket.
    _header, twelve, fourteen = world.shown(one.ts)
    assert twelve.text == f"*ATL-12*: In Progress → Done\n{outcome}"
    assert [(b.id, b.label, b.value) for b in twelve.actions] == [(UNMUTE, "Unmute", str(done.id))]
    assert len(fourteen.actions) == 3
    (again,) = world.shown(two.ts)
    assert [b.id for b in again.actions] == [UNMUTE]
    assert world.tracker.issues["ATL-12"].status == "In Progress"

    # A question set aside does not close for want of an answer.
    assert await world.flow.expire([world.proposals.get(done.id)]) == ([], None)
    # A second press on a button drawn before the mute shows the message as it is.
    assert await world.flow.decide(done.id, "priya", accept=True) == outcome
    assert world.tracker.issues["ATL-12"].status == "In Progress"


async def test_a_muted_ticket_is_not_asked_about(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()
    await world.flow.mute(sent.id, "priya")

    (after,), problem = await world.flow.send([world.record(REVIEW_12)])

    assert (after.state, problem) == (ProposalState.MUTED, None)
    assert len(world.chat.outbox) == 1
    # Sam is not held to Priya's mute.
    theirs = world.record(replace(DONE, to="sam", to_value="Blocked"))
    (asked,), _ = await world.flow.send([theirs])
    assert asked.state is ProposalState.SENT


async def test_unmute_opens_the_questions_again(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()
    await world.flow.mute(sent.id, "priya")
    (found_meanwhile,), _ = await world.flow.send([world.record(REVIEW_12)])

    outcome = await world.flow.unmute(sent.id, "priya")

    assert outcome == "Unmuted. I can ask you about ATL-12 again."
    assert not world.mutes.has("priya", "ATL-12")
    assert world.proposals.get(sent.id).state is ProposalState.SENT
    (question,) = world.shown(world.chat.outbox[0].ts)
    assert OPEN in question.text
    assert [b.id for b in question.actions] == [ACCEPT, REJECT, MUTE]
    # What was found while the ticket was muted was never asked. It is owed now.
    assert world.proposals.get(found_meanwhile.id).state is ProposalState.PENDING
    # The question can be answered as if it had never been set aside.
    assert await world.flow.decide(sent.id, "priya", accept=True) == (
        "Done. ATL-12 is now Done in Jira."
    )
    # An Unmute button drawn before that changes nothing now.
    assert "already answered" in await world.flow.unmute(sent.id, "priya")


async def test_a_mute_belongs_to_the_person_who_was_asked(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()
    with pytest.raises(ProposalError, match="Only the person who was asked"):
        await world.flow.mute(sent.id, "sam")
    assert not world.mutes.has("sam", "ATL-12")
    await world.flow.mute(sent.id, "priya")
    with pytest.raises(ProposalError, match="Only the person who was asked"):
        await world.flow.unmute(sent.id, "sam")
    assert world.mutes.has("priya", "ATL-12")
    # Muting twice is one mute, and taking it back twice is none.
    assert world.mutes.add("priya", "ATL-12") is False
    assert world.mutes.remove("priya", "ATL-12") is True
    assert world.mutes.remove("priya", "ATL-12") is False


# --- one message for several proposals --------------------------------------------


async def test_one_message_asks_about_everything_for_one_person(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    first, second = await world.asked_together(DONE, REVIEW)

    (message,) = world.chat.outbox
    assert message.to_user_id == "priya"
    header, twelve, fourteen = world.shown(message.ts)
    assert header == MessagePart("2 suggestions from standup.")
    assert twelve.text.startswith("*ATL-12* Retry &amp; resume imports\nYou said: ")
    assert fourteen.text == (
        "*ATL-14* Fix the dates\n"
        "You said: “ATL-14 is in review”\n"
        "Jira says *In Progress*. Move it to *In Review*?"
    )
    # Each question has its own pair of buttons, which name it.
    assert [(b.id, b.value) for b in twelve.actions] == [
        (ACCEPT, str(first.id)),
        (REJECT, str(first.id)),
        (MUTE, str(first.id)),
    ]
    assert [(b.id, b.value) for b in fourteen.actions] == [
        (ACCEPT, str(second.id)),
        (REJECT, str(second.id)),
        (MUTE, str(second.id)),
    ]
    # A notification shows the same words.
    assert message.text == "\n\n".join(part.text for part in (header, twelve, fourteen))
    assert first.message_ts == second.message_ts == f"{message.channel}/{message.ts}"
    assert (first.summary, second.summary) == ("Retry & resume imports", "Fix the dates")


async def test_an_answer_changes_only_its_own_part_of_the_message(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    first, second = await world.asked_together(DONE, REVIEW)
    message = world.chat.outbox[0]

    assert await world.flow.decide(second.id, "priya", accept=False) == (
        "Left as it is. I won't ask about moving ATL-14 to In Review again."
    )
    header, twelve, fourteen = world.shown(message.ts)
    assert header.text == "2 suggestions from standup."
    assert OPEN in twelve.text  # Still a question, with its buttons.
    assert len(twelve.actions) == 3
    assert fourteen == MessagePart(
        "*ATL-14*: In Progress → In Review\n"
        "Left as it is. I won't ask about moving ATL-14 to In Review again."
    )

    await world.flow.decide(first.id, "priya", accept=True)
    assert [part.text for part in world.shown(message.ts)[1:]] == [
        "*ATL-12*: In Progress → Done\nDone. ATL-12 is now Done in Jira.",
        fourteen.text,
    ]
    assert message.ts not in world.chat.buttons
    assert len(world.chat.edits) == 3  # One for the Reject, two for the Accept.
    assert world.tracker.issues["ATL-14"].status == "In Progress"


async def test_questions_that_close_together_update_their_message_once(
    demo_runtime: Runtime,
) -> None:
    world = World(demo_runtime)
    first, second = await world.asked_together(DONE, REVIEW)

    closed, problem = await world.flow.expire([first, second])

    assert [stored.id for stored in closed] == [first.id, second.id]
    assert problem is None
    ((_channel, _ts, text),) = world.chat.edits
    assert text.count("No answer within 5 working days") == 2
    assert world.chat.buttons == {}


async def test_the_person_asked_reads_who_wrote_the_words(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked(UNOWNED)
    assert "Sam Lee said: “ATL-30 is done”" in world.chat.outbox[0].text

    await world.flow.decide(sent.id, "priya", accept=True)
    # The ticket names both: who agreed to the change, and whose words it rests on.
    assert world.tracker.comments["ATL-30"] == [
        "Moved from In Progress to Done. Priya Nair accepted this change in Slack. "
        "Sam Lee wrote in standup: “ATL-30 is done”"
    ]

    # Someone who is not on the team list any more is not named.
    await world.asked(replace(REVIEW, speaker="guest"))
    assert "A teammate said: “ATL-14 is in review”" in world.chat.outbox[1].text


async def test_a_long_quote_is_cut_short(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    words = "ATL-12 is done, " + "and then a few more words " * 20
    sent = await world.asked(replace(DONE, evidence=words))

    said = world.chat.outbox[0].text.splitlines()[1]
    assert said.startswith("You said: “ATL-12 is done, and then a few more words")
    assert said.endswith("…”")
    assert len(said) <= len("You said: “…”") + LONGEST_QUOTE
    # The ticket's comment keeps every word.
    await world.flow.decide(sent.id, "priya", accept=True)
    assert world.tracker.comments["ATL-12"][0].endswith(f"“{words}”")


async def test_an_answer_stands_when_its_message_cannot_be_updated(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(demo_runtime)
    sent = await world.asked()

    async def unreachable(*_args: object, **_kwargs: object) -> None:
        raise PortError("Slack could not be reached.")

    monkeypatch.setattr(world.chat, "update_message", unreachable)
    assert await world.flow.decide(sent.id, "priya", accept=False) == (
        "Left as it is. I won't ask about moving ATL-12 to Done again. "
        "The message in Slack could not be updated. Slack could not be reached."
    )
    assert world.proposals.get(sent.id).state is ProposalState.REJECTED


async def test_one_message_goes_to_one_person(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    mine, theirs = world.record(DONE), world.record(replace(REVIEW, to="sam"))
    with pytest.raises(ValueError, match="one person"):
        await world.flow.send([mine, theirs])
    assert world.chat.outbox == []


async def test_a_ticket_that_cannot_be_read_does_not_hold_up_the_others(
    demo_runtime: Runtime,
) -> None:
    world = World(demo_runtime)
    gone, kept = world.record(replace(REVIEW, issue="ATL-99")), world.record(DONE)

    after, problem = await world.flow.send([gone, kept])

    assert [stored.state for stored in after] == [ProposalState.PENDING, ProposalState.SENT]
    assert problem is not None
    assert "ATL-99" in str(problem)
    (message,) = world.chat.outbox
    (question,) = world.shown(message.ts)  # Asked alone, so no count above it.
    assert question.text.startswith("*ATL-12*")


async def test_a_message_that_cannot_be_sent_leaves_its_questions_pending(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(demo_runtime)

    async def unreachable(*_args: object, **_kwargs: object) -> None:
        raise PortError("Slack could not be reached.")

    monkeypatch.setattr(world.chat, "send_direct_message", unreachable)
    after, problem = await world.flow.send([world.record(DONE), world.record(REVIEW)])

    assert [stored.state for stored in after] == [ProposalState.PENDING] * 2
    assert str(problem) == "Slack could not be reached."


async def test_more_questions_than_fit_go_in_another_message(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(flow_module, "MOST_IN_ONE_MESSAGE", 2)
    world = World(demo_runtime)
    first, second, third = await world.asked_together(DONE, REVIEW, UNOWNED)

    one, two = world.chat.outbox
    assert [part.text.split("\n")[0] for part in world.shown(one.ts)] == [
        "2 suggestions from standup.",
        "*ATL-12* Retry &amp; resume imports",
        "*ATL-14* Fix the dates",
    ]
    assert [part.text.split("\n")[0] for part in world.shown(two.ts)] == ["*ATL-30* Tidy the docs"]
    assert first.message_ts == second.message_ts != third.message_ts


async def test_two_answers_at_once_leave_the_message_showing_both(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(demo_runtime)
    first, second = await world.asked_together(DONE, REVIEW)
    message = world.chat.outbox[0]
    show = world.chat.update_message
    other: list[asyncio.Task[str]] = []

    async def slow_first_update(
        channel: str, ts: str, text: str, *, parts: Sequence[MessagePart] = ()
    ) -> None:
        if not other:
            # The second answer arrives while the first is still on its way to Slack.
            other.append(asyncio.create_task(world.flow.decide(second.id, "priya", accept=False)))
            await asyncio.sleep(0.05)
        await show(channel, ts, text, parts=parts)

    monkeypatch.setattr(world.chat, "update_message", slow_first_update)
    await world.flow.decide(first.id, "priya", accept=False)
    await other[0]

    # The message ends as both answers left it, whichever drawing reached Slack first.
    assert [OPEN in part.text for part in world.shown(message.ts)[1:]] == [False, False]
    assert message.ts not in world.chat.buttons


def test_the_team_record_links_chat_and_tracker(demo_runtime: Runtime) -> None:
    assert demo_runtime.team.get() is None
    team = Team(
        project="ATL",
        channel="standup",
        owner_chat_id="you",
        people=(Person(name="Priya", chat_id="priya", tracker_id="acct-1"),),
    )
    demo_runtime.team.save(team, actor="test")
    assert demo_runtime.team.get() == team
    assert team.tracker_id("priya") == "acct-1"
    assert team.name_of("priya") == "Priya"
    assert team.name_of("stranger") is None
    assert team.chat_id("acct-1") == "priya"
    assert team.chat_id("acct-9") is None
    assert team.tracker_id("stranger") != "acct-1"
