"""Activity: every proposal, and what became of it, read from what is already stored.

Nothing here writes. A proposal's history is the events recorded each time it
moved from one state to the next.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from hygienebot.datahome.models import EventRow, ProposalRow
from hygienebot.services.proposals import ProposalState, StoredProposal, stored_from

MOST_ROWS = 200
"""How many proposals the page shows, newest first."""

# The moves that count as an answer: a press, or the person changing the ticket
# themselves. A question that expired was never answered, and a mute can be undone.
ANSWERS = frozenset({ProposalState.ACCEPTED, ProposalState.REJECTED, ProposalState.RESOLVED})


@dataclass(frozen=True)
class Step:
    """One move in a proposal's life."""

    at: datetime
    actor: str
    to: ProposalState
    before: ProposalState | None
    """The state it moved from. None for the moment it was found."""


@dataclass(frozen=True)
class Activity:
    """One proposal with its history, oldest step first."""

    stored: StoredProposal
    found_at: datetime
    steps: tuple[Step, ...]

    @property
    def answered_after(self) -> timedelta | None:
        """How long the question waited, from first being asked to its answer."""
        asked = next((step.at for step in self.steps if step.to is ProposalState.SENT), None)
        if asked is None:
            return None
        for step in self.steps:
            if step.to in ANSWERS and step.at >= asked:
                return step.at - asked
        return None


def _state(value: object) -> ProposalState | None:
    try:
        return ProposalState(str(value))
    except ValueError:
        return None


class ActivityService:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def recent(self, limit: int = MOST_ROWS) -> list[Activity]:
        """The newest proposals, newest first, each with every step it has taken."""
        with self._sessions() as session:
            rows = session.scalars(
                select(ProposalRow).order_by(ProposalRow.id.desc()).limit(limit)
            ).all()
            if not rows:
                return []
            oldest = min(row.created_at for row in rows)
            events = session.scalars(
                select(EventRow)
                .where(EventRow.kind.like("proposal.%"), EventRow.at >= oldest)
                .order_by(EventRow.id)
            ).all()
            steps: dict[int, list[Step]] = {row.id: [] for row in rows}
            for event in events:
                proposal_id = event.data.get("proposal")
                found = event.kind == "proposal.found"
                to = ProposalState.PENDING if found else _state(event.kind.partition(".")[2])
                if not isinstance(proposal_id, int) or proposal_id not in steps or to is None:
                    continue
                before = None if found else _state(event.data.get("from"))
                steps[proposal_id].append(Step(event.at, event.actor, to, before))
            return [
                Activity(stored_from(row), row.created_at, tuple(steps[row.id])) for row in rows
            ]
