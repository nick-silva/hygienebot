"""A proposal's life after it is found: asking the owner, and acting on the answer."""

from __future__ import annotations

from hygienebot.ports import ChatAction, ChatPort, PortError, TrackerPort
from hygienebot.services.proposals import (
    ProposalError,
    ProposalService,
    ProposalState,
    StoredProposal,
)

ACCEPT = "proposal.accept"
REJECT = "proposal.reject"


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


class ProposalFlow:
    def __init__(self, proposals: ProposalService, chat: ChatPort, tracker: TrackerPort) -> None:
        self._proposals = proposals
        self._chat = chat
        self._tracker = tracker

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
        if stored.state is not ProposalState.SENT:
            return f"This was already answered ({stored.state.value})."

        if not accept:
            self._proposals.move(proposal_id, ProposalState.REJECTED, actor=by)
            outcome = f"Left as it is. I won't ask about moving {p.issue} to {p.to_value} again."
        else:
            self._proposals.move(proposal_id, ProposalState.ACCEPTED, actor=by)
            outcome = await self._apply(stored)
        await self._replace(stored, outcome)
        return outcome

    async def _apply(self, stored: StoredProposal) -> str:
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
        self._proposals.move(stored.id, ProposalState.APPLIED, actor="bot")
        return f"Done. {p.issue} is now {p.to_value} in Jira."

    async def _replace(self, stored: StoredProposal, outcome: str) -> None:
        channel, _, ts = (stored.message_ts or "").partition("/")
        if channel and ts:
            p = stored.proposal
            change = f"{_plain(p.from_value)} \u2192 {_plain(p.to_value)}"
            text = f"*{p.issue}*: {change}\n{_plain(outcome)}"
            await self._chat.update_message(channel, ts, text)
