"""Asking a ticket's owner, and acting on the answer."""

from __future__ import annotations

import pytest

from hygienebot.detection import Proposal
from hygienebot.fakes import FakeChat, FakeTracker
from hygienebot.ports import ChatMember, PortError, TrackerIssue, TrackerProject
from hygienebot.runtime import Runtime
from hygienebot.services.flow import ACCEPT, REJECT, ProposalFlow
from hygienebot.services.proposals import ProposalError, ProposalState, StoredProposal
from hygienebot.services.team import Person, Team

pytestmark = pytest.mark.anyio

DONE = Proposal(
    "ATL-12", "status_drift", "priya", "status", "In Progress", "Done", "ATL-12 is <done>", "high"
)


class World:
    def __init__(self, runtime: Runtime) -> None:
        self.chat = FakeChat("Example", [ChatMember("priya", "Priya"), ChatMember("sam", "Sam")])
        self.tracker = FakeTracker(
            projects=[TrackerProject("ATL", "Atlas")],
            issues=[
                TrackerIssue("ATL-12", "Story", "Retry & resume imports", "In Progress", "priya")
            ],
            workflow={"In Progress": ["In Review", "Done"], "In Review": ["Done"], "Done": []},
        )
        self.proposals = runtime.proposals
        self.flow = ProposalFlow(
            runtime.proposals, self.chat, self.tracker, name_of={"priya": "Priya Nair"}.get
        )

    async def asked(self) -> StoredProposal:
        stored = self.proposals.record(DONE)
        assert stored is not None
        return await self.flow.send(stored)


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
    channel, ts, text = world.chat.edits[0]
    assert (channel, ts) == ("dm-priya", world.chat.outbox[0].ts)
    assert "Done. ATL-12 is now Done in Jira." in text
    assert world.chat.buttons == {}  # The buttons are gone once it is answered.

    # A second press changes nothing.
    assert "already answered" in await world.flow.decide(sent.id, "priya", accept=True)
    assert len(world.chat.edits) == 1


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
    world.flow = ProposalFlow(world.proposals, world.chat, world.tracker)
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


async def test_an_unanswered_question_closes_and_loses_its_buttons(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    sent = await world.asked()
    message = world.chat.outbox[0]

    assert await world.flow.expire(sent) is True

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

    assert await world.flow.expire(sent) is False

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
    after = await world.flow.send(stored)
    assert after.state is ProposalState.RESOLVED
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
