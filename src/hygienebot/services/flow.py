"""A proposal's life after it is found: asking the owner, and acting on the answer."""

from __future__ import annotations

from collections.abc import Callable

from hygienebot.ports import ChatAction, ChatPort, PortError, TrackerPort
from hygienebot.services.proposals import (
    ProposalError,
    ProposalService,
    ProposalState,
    StoredProposal,
)

ACCEPT = "proposal.accept"
REJECT = "proposal.reject"
ANSWER_WITHIN_WORKING_DAYS = 5
"""How long a question waits for its answer before it closes by itself."""


def _plain(text: str) -> str:
    """Text from a person or the tracker, made safe to show inside a chat message."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def question(stored: StoredProposal, summary: str) -> str:
    p = stored.proposal
    return (
        f"*{p.issue}* {_plain(summary)}\n"
        f"You said: \u201c{_plain(p.evidence)}\u201d\n"
        f"Jira says *{_plain(p.from_value)}*. Move it to *{_plain(p.to_value)}*?"
    )


def comment(stored: StoredProposal, accepted_by: str | None) -> str:
    """What the bot writes on a ticket it moved: the change, who said yes, and their words."""
    p = stored.proposal
    who = accepted_by or "The person who was asked"
    return (
        f"Moved from {p.from_value} to {p.to_value}. {who} accepted this change in Slack, "
        f"after writing in standup: \u201c{p.evidence}\u201d"
    )


def _expired(stored: StoredProposal) -> str:
    p = stored.proposal
    return (
        f"No answer within {ANSWER_WITHIN_WORKING_DAYS} working days, so I left it as it is. "
        f"I won't ask about moving {p.issue} to {p.to_value} again."
    )


class ProposalFlow:
    def __init__(
        self,
        proposals: ProposalService,
        chat: ChatPort,
        tracker: TrackerPort,
        *,
        name_of: Callable[[str], str | None] = lambda _chat_id: None,
    ) -> None:
        self._proposals = proposals
        self._chat = chat
        self._tracker = tracker
        self._name_of = name_of

    async def send(self, stored: StoredProposal) -> StoredProposal:
        """Ask the owner, unless the tracker has caught up by itself in the meantime."""
        p = stored.proposal
        issue = await self._tracker.get_issue(p.issue)
        if issue.status != p.from_value:
            return self._proposals.move(
                stored.id, ProposalState.RESOLVED, actor="bot", note=f"Already {issue.status}."
            )
        sent = await self._chat.send_direct_message(
            p.to,
            question(stored, issue.summary),
            actions=(
                ChatAction(ACCEPT, "Accept", str(stored.id), primary=True),
                ChatAction(REJECT, "Reject", str(stored.id)),
            ),
        )
        return self._proposals.move(
            stored.id, ProposalState.SENT, actor="bot", message_ts=f"{sent.channel}/{sent.ts}"
        )

    async def decide(self, proposal_id: int, by: str, *, accept: bool) -> str:
        """Carry out the owner's answer and return the line that replaces the buttons."""
        stored = self._proposals.get(proposal_id)
        p = stored.proposal
        if by != p.to:
            raise ProposalError("Only the person who was asked can answer this.")
        if stored.state is ProposalState.EXPIRED:
            # Its buttons outlive it when the message could not be updated at the time.
            outcome = _expired(stored)
            await self._replace(stored, outcome)
            return outcome
        if stored.state is not ProposalState.SENT:
            return f"This was already answered ({stored.state.value})."

        if not accept:
            self._proposals.move(proposal_id, ProposalState.REJECTED, actor=by)
            outcome = f"Left as it is. I won't ask about moving {p.issue} to {p.to_value} again."
        else:
            self._proposals.move(proposal_id, ProposalState.ACCEPTED, actor=by)
            outcome = await self._apply(stored, by)
        await self._replace(stored, outcome)
        return outcome

    async def expire(self, stored: StoredProposal) -> bool:
        """Close a question that went unanswered for too long, and take its buttons away.

        False means it was answered in the meantime, and nothing changed. When
        the message cannot be updated, the question is closed all the same and
        PortError says why. A press on one of its buttons then updates it.
        """
        try:
            closed = self._proposals.move(stored.id, ProposalState.EXPIRED, actor="bot")
        except ProposalError:
            return False
        await self._replace(closed, _expired(closed))
        return True

    async def _apply(self, stored: StoredProposal, by: str) -> str:
        p = stored.proposal
        try:
            # Read the ticket again: it may have moved while the question sat unanswered.
            issue = await self._tracker.get_issue(p.issue)
            if issue.status != p.from_value:
                self._proposals.move(
                    stored.id, ProposalState.RESOLVED, actor="bot", note=f"Now {issue.status}."
                )
                return f"{p.issue} is already {issue.status}, so I changed nothing."
            await self._tracker.move_issue(p.issue, p.to_value)
        except PortError as error:
            self._proposals.move(stored.id, ProposalState.FAILED, actor="bot", note=str(error))
            return f"I could not move {p.issue}. {error}"
        done = f"Done. {p.issue} is now {p.to_value} in Jira."
        try:
            await self._tracker.add_comment(p.issue, comment(stored, self._name_of(by)))
        except PortError as error:
            # The ticket did move, which is what was asked for. Only the note is missing.
            self._proposals.move(
                stored.id,
                ProposalState.APPLIED,
                actor="bot",
                note=f"The comment was not added. {error}",
            )
            return f"{done} I could not add my comment to the ticket."
        self._proposals.move(stored.id, ProposalState.APPLIED, actor="bot")
        return done

    async def _replace(self, stored: StoredProposal, outcome: str) -> None:
        channel, _, ts = (stored.message_ts or "").partition("/")
        if channel and ts:
            p = stored.proposal
            change = f"{_plain(p.from_value)} \u2192 {_plain(p.to_value)}"
            text = f"*{p.issue}*: {change}\n{_plain(outcome)}"
            await self._chat.update_message(channel, ts, text)
