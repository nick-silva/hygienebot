"""A proposal's life after it is found: asking the owner, and acting on the answer.

The proposals from one update reach each person in one message, with a pair
of buttons for each. An answer changes only its own part of that message.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import NamedTuple

from hygienebot.chatkinds import SLACK, ChatKind
from hygienebot.ports import (
    ChatAction,
    ChatForm,
    ChatPort,
    MessagePart,
    PortError,
    TrackerPort,
)
from hygienebot.services.mutes import MuteService
from hygienebot.services.proposals import (
    ProposalError,
    ProposalService,
    ProposalState,
    StoredProposal,
)

ACCEPT = "proposal.accept"
REJECT = "proposal.reject"
MUTE = "proposal.mute"
UNMUTE = "proposal.unmute"
CHOOSE = "proposal.choose"
"""A press on one status among several. Each button's own id starts with this."""
MOST_CHOICES = 4
"""Statuses offered in one question: the suggested one, then the first of the others."""
REJECT_NOTE = "proposal.reject.note"
"""The form that takes a note with a Reject."""
ANSWER_WITHIN_WORKING_DAYS = 5
"""How long a question waits for its answer before it closes by itself."""
MOST_IN_ONE_MESSAGE = 10
"""Questions in one message, at most. More go in another. A chat system may hold fewer."""
LONGEST_QUOTE = 300
"""How much of a person's words a question shows. Longer words are cut, and marked as cut."""
DRAW_WAIT_SECONDS = 30.0
"""How long a message waits for another drawing of a message to finish."""
LONGEST_NOTE = 500
"""How much a person can write with a Reject."""
NO_COMMENT = "The comment was not added."


class Batch(NamedTuple):
    """Proposals after the bot acted on several at once."""

    proposals: list[StoredProposal]
    """Each one as it is now."""
    problem: PortError | None
    """The first thing that went wrong, if anything did."""


def _shortened(words: str) -> str:
    if len(words) <= LONGEST_QUOTE:
        return words
    cut = words[:LONGEST_QUOTE]
    return (cut.rsplit(" ", 1)[0] or cut) + "…"


def by_recipient(proposals: Sequence[StoredProposal]) -> list[list[StoredProposal]]:
    """Proposals grouped by the person they go to, in the order each person first appears."""
    groups: dict[str, list[StoredProposal]] = {}
    for stored in proposals:
        groups.setdefault(stored.proposal.to, []).append(stored)
    return list(groups.values())


def choices_of(stored: StoredProposal) -> tuple[str, ...]:
    """The statuses to offer when the bot is not sure which one the words mean.

    Empty when it is sure, or when the ticket can only move one way. The
    suggested status comes first.
    """
    p = stored.proposal
    if p.confidence != "medium":
        return ()
    others = tuple(status for status in p.choices if status not in (p.to_value, p.from_value))
    if not others:
        return ()
    return (p.to_value, *others)[:MOST_CHOICES]


def question(
    stored: StoredProposal,
    summary: str | None,
    said_by: str = "You",
    notes: str | None = None,
    kind: ChatKind = SLACK,
) -> str:
    """One proposal as a question: the ticket, the words it rests on, and the change.

    `notes` names the notes the words come from, such as "Standup notes from
    Sam", when the person did not write them down themselves. A proposal that
    follows a rejected one quotes the note the person wrote with that Reject.
    """
    p = stored.proposal
    _plain, bold = kind.plain, kind.bold
    title = f"{bold(p.issue)} {_plain(summary)}" if summary else bold(p.issue)
    if p.follows:
        lead = "Your note said"
    elif notes is None:
        lead = f"{_plain(said_by)} said"
    else:
        who = "you" if said_by == "You" else said_by
        lead = f"{_plain(notes)} say {_plain(who)} said"
    if choices_of(stored):
        ask = (
            f"I think that means {bold(_plain(p.to_value))}, but I am not sure. "
            "Which status is right?"
        )
    else:
        ask = f"Move it to {bold(_plain(p.to_value))}?"
    return (
        f"{title}\n"
        f"{lead}: “{_plain(_shortened(p.evidence))}”\n"
        f"Jira says {bold(_plain(p.from_value))}. {ask}"
    )


def outcome(stored: StoredProposal) -> str:
    """What became of a proposal, as a sentence for the person who was asked."""
    p = stored.proposal
    again = f"I won't ask about moving {p.issue} to {p.to_value} again."
    match stored.state:
        case ProposalState.APPLIED:
            done = f"Done. {p.issue} is now {p.to_value} in Jira."
            if stored.note and stored.note.startswith(NO_COMMENT):
                return f"{done} I could not add my comment to the ticket."
            return done
        case ProposalState.REJECTED:
            if stored.note:
                return f"Left as it is. {again} Your note: “{stored.note}”"
            return f"Left as it is. {again}"
        case ProposalState.EXPIRED:
            days = ANSWER_WITHIN_WORKING_DAYS
            return f"No answer within {days} working days, so I left it as it is. {again}"
        case ProposalState.RESOLVED:
            return stored.note or f"{p.issue} changed in Jira by itself, so I changed nothing."
        case ProposalState.FAILED:
            return f"I could not move {p.issue}. {stored.note or ''}".rstrip()
        case ProposalState.ACCEPTED:
            return f"Accepted. Moving {p.issue} in Jira now."
        case ProposalState.MUTED:
            return f"Muted. I won't ask you about {p.issue} until you unmute it."
        case ProposalState.UNSENT:
            return f"I could not send this question, so I left {p.issue} as it is."
        case ProposalState.SHADOW:
            return "Found in shadow mode, so nobody was asked."
        case _:
            return "Waiting for an answer."


def comment(
    stored: StoredProposal,
    accepted_by: str | None,
    said_by: str | None = None,
    notes: str | None = None,
    chat: str = SLACK.name,
) -> str:
    """What the bot writes on a ticket it moved: the change, who said yes, and the words.

    `said_by` names whoever the words are from, when that was not the person
    who accepted. `notes` names the notes they were taken down in, if any.
    `chat` names the chat system the person accepted in.
    """
    p = stored.proposal
    who = accepted_by or "The person who was asked"
    moved = f"Moved from {p.from_value} to {p.to_value}. {who} accepted this change in {chat}"
    if p.follows:
        return f"{moved}, after writing to the bot: “{p.evidence}”"
    if notes is not None:
        whose = f"{said_by} saying" if said_by else "them saying"
        return f"{moved}. {notes} record {whose}: “{p.evidence}”"
    if said_by is None:
        return f"{moved}, after writing in standup: “{p.evidence}”"
    return f"{moved}. {said_by} wrote in standup: “{p.evidence}”"


def note_form(stored: StoredProposal, kind: ChatKind = SLACK) -> ChatForm:
    """The form a Reject opens: the change being turned down, and room to say why."""
    p = stored.proposal
    return ChatForm(
        id=REJECT_NOTE,
        value=str(stored.id),
        title="Reject this suggestion",
        text=f"{kind.bold(p.issue)}: {kind.plain(p.from_value)} → {kind.plain(p.to_value)}",
        label="What is the real status?",
        submit="Reject",
        hint="You can leave this empty. Nothing changes in Jira either way.",
        longest=LONGEST_NOTE,
    )


def _tidy_note(words: str | None) -> str | None:
    """A note as it is kept: on one line, without space at its ends, and not too long."""
    note = " ".join((words or "").split())[:LONGEST_NOTE]
    return note or None


def _answered(stored: StoredProposal, kind: ChatKind) -> str:
    p = stored.proposal
    change = f"{kind.plain(p.from_value)} → {kind.plain(p.to_value)}"
    return f"{kind.bold(p.issue)}: {change}\n{kind.plain(outcome(stored))}"


def _buttons(stored: StoredProposal) -> tuple[ChatAction, ...]:
    value = str(stored.id)
    choices = choices_of(stored)
    if choices:
        # The bot is not sure, so the person picks the status and is not asked yes or no.
        return (
            *(
                ChatAction(f"{CHOOSE}.{place}", status, f"{value}|{status}", primary=place == 0)
                for place, status in enumerate(choices)
            ),
            ChatAction(REJECT, "None of these", value),
            ChatAction(MUTE, "Mute", value),
        )
    return (
        ChatAction(ACCEPT, "Accept", value, primary=True),
        ChatAction(REJECT, "Reject", value),
        ChatAction(MUTE, "Mute", value),
    )


class ProposalFlow:
    def __init__(
        self,
        proposals: ProposalService,
        chat: ChatPort,
        tracker: TrackerPort,
        mutes: MuteService,
        *,
        name_of: Callable[[str], str | None] = lambda _chat_id: None,
    ) -> None:
        self._proposals = proposals
        self._chat = chat
        self._kind = chat.kind
        self._tracker = tracker
        self._mutes = mutes
        self._name_of = name_of
        # Answers arrive on several threads at once. Messages are drawn one at a
        # time, so two drawings of the same message cannot land out of order.
        self._drawing = threading.Lock()

    async def send(self, proposals: Sequence[StoredProposal]) -> Batch:
        """Ask one person about their proposals, in one message with buttons for each.

        Each ticket is read again first, and one that has caught up by itself
        is not asked about. Neither is a ticket the person muted: its proposal
        waits until they unmute it. A proposal that could not be sent stays
        pending, to be sent later, and `problem` says why.
        """
        if len({stored.proposal.to for stored in proposals}) > 1:
            raise ValueError("One message goes to one person.")
        now = {stored.id: stored for stored in proposals}
        asking: list[tuple[StoredProposal, str]] = []
        problem: PortError | None = None
        for stored in proposals:
            p = stored.proposal
            if self._mutes.has(p.to, p.issue):
                now[stored.id] = self._proposals.move(stored.id, ProposalState.MUTED, actor="bot")
                continue
            try:
                issue = await self._tracker.get_issue(p.issue)
            except PortError as error:
                problem = problem or error
                continue  # One ticket that cannot be read does not hold up the others.
            if issue.status != p.from_value:
                now[stored.id] = self._proposals.move(
                    stored.id, ProposalState.RESOLVED, actor="bot", note=f"Already {issue.status}."
                )
            else:
                asking.append((stored, issue.summary))

        most = min(MOST_IN_ONE_MESSAGE, self._kind.most_asked_at_once)
        for start in range(0, len(asking), most):
            batch = asking[start : start + most]
            text, parts = self._compose([(stored, summary, True) for stored, summary in batch])
            try:
                sent = await self._chat.send_direct_message(
                    batch[0][0].proposal.to, text, parts=parts
                )
            except PortError as error:
                problem = problem or error
                break
            where = f"{sent.channel}/{sent.ts}"
            for stored, summary in batch:
                now[stored.id] = self._proposals.move(
                    stored.id, ProposalState.SENT, actor="bot", message_ts=where, summary=summary
                )
        return Batch(list(now.values()), problem)

    async def ask_why(self, proposal_id: int, by: str, trigger: str) -> str | None:
        """Reject was pressed: show the form that takes a note with it.

        None means the form is open, and the question stays open until the
        form is sent. When the form cannot be shown the Reject counts at once,
        without a note, and what became of it comes back as from `decide`.
        """
        stored = self._proposals.get(proposal_id)
        if by != stored.proposal.to:
            raise ProposalError("Only the person who was asked can answer this.")
        if stored.state is ProposalState.SENT:
            try:
                await self._chat.open_form(trigger, note_form(stored, self._kind))
            except PortError:
                pass  # A press must not be lost because a form did not open.
            else:
                return None
        return await self.decide(proposal_id, by, accept=False)

    async def decide(
        self, proposal_id: int, by: str, *, accept: bool, note: str | None = None
    ) -> str:
        """Carry out the owner's answer, show it in the message, and say what became of it.

        `note` is what the person wrote with a Reject, if anything.
        """
        stored = self._proposals.get(proposal_id)
        p = stored.proposal
        if by != p.to:
            raise ProposalError("Only the person who was asked can answer this.")
        if stored.state is not ProposalState.SENT:
            return await self._too_late(stored)

        if accept:
            after = await self._carry_out(
                self._proposals.move(proposal_id, ProposalState.ACCEPTED, actor=by), by
            )
        else:
            after = self._proposals.move(
                proposal_id, ProposalState.REJECTED, actor=by, note=_tidy_note(note)
            )
        return self._with(outcome(after), await self._draw_each([after]))

    async def choose(self, proposal_id: int, by: str, status: str) -> str:
        """The owner picked a status from those offered. Move the ticket there.

        Picking the suggested status is an Accept. Picking another one changes
        what the proposal asks for, and the history keeps what was suggested.
        """
        stored = self._proposals.get(proposal_id)
        p = stored.proposal
        if by != p.to:
            raise ProposalError("Only the person who was asked can answer this.")
        if stored.state is not ProposalState.SENT:
            return await self._too_late(stored)
        if status == p.to_value:
            return await self.decide(proposal_id, by, accept=True)
        if status not in choices_of(stored):
            raise ProposalError(f"{status} is not one of the statuses that were offered.")
        accepted = self._proposals.move(
            proposal_id,
            ProposalState.ACCEPTED,
            actor=by,
            to_value=status,
            note=f"Chosen in place of {p.to_value}.",
        )
        after = await self._carry_out(accepted, by)
        return self._with(outcome(after), await self._draw_each([after]))

    async def _carry_out(self, accepted: StoredProposal, by: str) -> StoredProposal:
        """Take the buttons away, then make the accepted change in the tracker."""
        # At once: the tracker can take seconds, and buttons that still look
        # live invite a second press.
        await self._draw_each([accepted])
        return await self._apply(accepted, by)

    async def mute(self, proposal_id: int, by: str) -> str:
        """Stop asking this person about this ticket, until they say otherwise.

        Every open question to them about the ticket is set aside, in whichever
        message it is, and gets a button that takes the mute back.
        """
        stored = self._proposals.get(proposal_id)
        p = stored.proposal
        if by != p.to:
            raise ProposalError("Only the person who was asked can answer this.")
        if stored.state is not ProposalState.SENT:
            return await self._too_late(stored)
        self._mutes.add(by, p.issue)
        muted = []
        for other in self._proposals.about(by, p.issue, ProposalState.SENT):
            try:
                muted.append(self._proposals.move(other.id, ProposalState.MUTED, actor=by))
            except ProposalError:
                continue  # Answered at the same moment. That answer stands.
        said = outcome(replace(stored, state=ProposalState.MUTED))
        return self._with(said, await self._draw_each(muted))

    async def unmute(self, proposal_id: int, by: str) -> str:
        """Take a mute back. Each question it set aside is open again, as it was."""
        stored = self._proposals.get(proposal_id)
        p = stored.proposal
        if by != p.to:
            raise ProposalError("Only the person who was asked can answer this.")
        if stored.state is not ProposalState.MUTED:
            return await self._too_late(stored)
        self._mutes.remove(by, p.issue)
        back = []
        for other in self._proposals.about(by, p.issue, ProposalState.MUTED):
            # One found while the ticket was muted was never asked. It is asked now.
            to = ProposalState.SENT if other.message_ts else ProposalState.PENDING
            try:
                back.append(self._proposals.move(other.id, to, actor=by))
            except ProposalError:
                continue
        said = f"Unmuted. I can ask you about {p.issue} again."
        return self._with(said, await self._draw_each(back))

    async def expire(self, due: Sequence[StoredProposal]) -> Batch:
        """Close each question that went unanswered for too long, and take away its buttons.

        `proposals` are the questions closed: one answered in the meantime is
        left as it is. Each message is updated once. When one cannot be, its
        questions are closed all the same and `problem` says why. A press on
        one of its buttons updates it then.
        """
        closed: list[StoredProposal] = []
        for stored in due:
            try:
                closed.append(self._proposals.move(stored.id, ProposalState.EXPIRED, actor="bot"))
            except ProposalError:
                continue  # Answered at the last moment.
        return Batch(closed, await self._draw_each(closed))

    async def _too_late(self, stored: StoredProposal) -> str:
        """A press on a button that should no longer be there.

        The message was drawn before an answer landed, or could not be updated
        when the question closed. Show it as it is now. An answer still being
        carried out shows itself when done.
        """
        if stored.state is not ProposalState.ACCEPTED:
            await self._draw(stored)
        if stored.state in (ProposalState.EXPIRED, ProposalState.MUTED):
            return outcome(stored)
        return f"This was already answered ({stored.state.value})."

    async def _draw_each(self, changed: Sequence[StoredProposal]) -> PortError | None:
        """Show each message these proposals are in, once. The first failure comes back."""
        problem: PortError | None = None
        for stored in {stored.message_ts: stored for stored in changed}.values():
            try:
                await self._draw(stored)
            except PortError as error:
                problem = problem or error
        return problem

    def _with(self, said: str, problem: PortError | None) -> str:
        if problem is None:
            return said
        # What was asked for stands. The message catches up at the next press on it.
        return f"{said} The message in {self._kind.name} could not be updated. {problem}"

    async def _apply(self, stored: StoredProposal, by: str) -> StoredProposal:
        p = stored.proposal
        try:
            # Read the ticket again: it may have moved while the question sat unanswered.
            issue = await self._tracker.get_issue(p.issue)
            if issue.status != p.from_value:
                return self._proposals.move(
                    stored.id,
                    ProposalState.RESOLVED,
                    actor="bot",
                    note=f"{p.issue} is already {issue.status}, so I changed nothing.",
                )
            await self._tracker.move_issue(p.issue, p.to_value)
        except PortError as error:
            return self._proposals.move(
                stored.id, ProposalState.FAILED, actor="bot", note=str(error)
            )
        try:
            await self._tracker.add_comment(
                p.issue,
                comment(
                    stored,
                    self._name_of(by),
                    self._writer(stored),
                    self._notes(stored),
                    self._kind.name,
                ),
            )
        except PortError as error:
            # The ticket did move, which is what was asked for. Only the note is missing.
            return self._proposals.move(
                stored.id, ProposalState.APPLIED, actor="bot", note=f"{NO_COMMENT} {error}"
            )
        return self._proposals.move(stored.id, ProposalState.APPLIED, actor="bot")

    def _writer(self, stored: StoredProposal) -> str | None:
        """Who wrote the words a proposal rests on, when it was not the person asked."""
        p = stored.proposal
        if not p.speaker or p.speaker == p.to:
            return None
        return self._name_of(p.speaker) or "A teammate"

    def _notes(self, stored: StoredProposal) -> str | None:
        """What to call the notes a proposal's words come from. None when there are none."""
        p = stored.proposal
        if not p.noted_by:
            return None
        taker = self._name_of(p.noted_by)
        return f"Standup notes from {taker}" if taker else "The standup notes"

    def _compose(
        self, items: Sequence[tuple[StoredProposal, str | None, bool]]
    ) -> tuple[str, list[MessagePart]]:
        """A message about these proposals, each with its ticket's title and whether it is open.

        An open one is a question with its buttons. Any other shows what became of it.
        """
        parts: list[MessagePart] = []
        if len(items) > 1:
            parts.append(MessagePart(f"{len(items)} suggestions from standup."))
        for stored, summary, still_open in items:
            if still_open:
                asked = question(
                    stored, summary, self._writer(stored) or "You", self._notes(stored), self._kind
                )
                parts.append(MessagePart(asked, _buttons(stored)))
            elif stored.state is ProposalState.MUTED:
                back = ChatAction(UNMUTE, "Unmute", str(stored.id))
                parts.append(MessagePart(_answered(stored, self._kind), (back,)))
            else:
                parts.append(MessagePart(_answered(stored, self._kind)))
        return "\n\n".join(part.text for part in parts), parts

    async def _draw(self, stored: StoredProposal) -> None:
        """Show the message that asks about this proposal as things stand now."""
        where = stored.message_ts or ""
        channel, _, ts = where.partition("/")
        if not (channel and ts):
            return
        # Wait off this thread's event loop. A wait that runs out draws all the same.
        held = await asyncio.to_thread(self._drawing.acquire, timeout=DRAW_WAIT_SECONDS)
        try:
            items = self._proposals.on_message(where)
            if not items:
                return
            text, parts = self._compose(
                [(item, item.summary, item.state is ProposalState.SENT) for item in items]
            )
            await self._chat.update_message(channel, ts, text, parts=parts)
        finally:
            if held:
                self._drawing.release()
