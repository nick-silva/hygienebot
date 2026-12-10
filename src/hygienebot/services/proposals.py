"""Proposals: recorded once, moved through their states, never repeated."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from hygienebot.clock import Clock, working_days_after
from hygienebot.datahome.db import transaction
from hygienebot.datahome.models import EventRow, ProposalRow
from hygienebot.detection.drift import Proposal


class ProposalState(StrEnum):
    PENDING = "pending"
    """Found, and not yet shown to anyone."""
    SENT = "sent"
    ACCEPTED = "accepted"
    """The person said yes. The change is not in the tracker yet."""
    APPLIED = "applied"
    """The tracker confirmed the change."""
    REJECTED = "rejected"
    RESOLVED = "resolved"
    """The gap closed by itself before anyone had to act."""
    FAILED = "failed"
    EXPIRED = "expired"
    """Nobody answered in the time allowed. Nothing was changed."""
    MUTED = "muted"
    """The person asked not to hear about this ticket. It waits until they take that back."""
    UNSENT = "unsent"
    """It could not be shown to anyone in the time allowed. Nothing was changed."""
    SHADOW = "shadow"
    """Found while the team was in shadow mode. Nobody was asked."""


# Where each state may go next. Anything else is a bug, and is refused.
NEXT: dict[ProposalState, frozenset[ProposalState]] = {
    ProposalState.PENDING: frozenset(
        {
            ProposalState.SENT,
            ProposalState.RESOLVED,
            ProposalState.UNSENT,
            ProposalState.MUTED,
        }
    ),
    ProposalState.SENT: frozenset(
        {
            ProposalState.ACCEPTED,
            ProposalState.REJECTED,
            ProposalState.RESOLVED,
            ProposalState.EXPIRED,
            ProposalState.MUTED,
        }
    ),
    # Taking a mute back puts a proposal where it was: asked, or still to be asked.
    ProposalState.MUTED: frozenset({ProposalState.SENT, ProposalState.PENDING}),
    ProposalState.ACCEPTED: frozenset(
        {ProposalState.APPLIED, ProposalState.FAILED, ProposalState.RESOLVED}
    ),
    ProposalState.FAILED: frozenset({ProposalState.APPLIED, ProposalState.RESOLVED}),
    ProposalState.APPLIED: frozenset(),
    ProposalState.REJECTED: frozenset(),
    ProposalState.RESOLVED: frozenset(),
    ProposalState.EXPIRED: frozenset(),
    ProposalState.UNSENT: frozenset(),
    ProposalState.SHADOW: frozenset(),
}


OPEN = frozenset(
    {
        ProposalState.PENDING,
        ProposalState.SENT,
        ProposalState.MUTED,
        ProposalState.ACCEPTED,
        ProposalState.FAILED,
    }
)
"""The states in which a proposal is still being asked about or carried out."""


class ProposalError(Exception):
    """A proposal was asked to do something its state does not allow."""


@dataclass(frozen=True)
class StoredProposal:
    id: int
    proposal: Proposal
    state: ProposalState
    note: str | None
    message_ts: str | None
    """The message that asks about it, as "channel/ts". Other proposals may share it."""
    summary: str | None = None
    """The ticket's title, as that message showed it."""


def fingerprint(proposal: Proposal, *, shadow: bool = False) -> str:
    """The same ticket, gap and suggested change always give the same value.

    A proposal raised by the note on a rejected one is the exception. The
    person's own note is a new reason to ask, so it counts once for that note
    even when the same change was asked about before. One found in shadow
    mode is another: it is kept once, and does not stop the same change from
    being asked about after the team goes live.
    """
    parts: tuple[str, ...] = (proposal.issue, proposal.gap, proposal.field, proposal.to_value)
    if proposal.follows:
        parts = (*parts, f"follows:{proposal.follows}")
    if shadow:
        parts = (*parts, "shadow")
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def stored_from(row: ProposalRow) -> StoredProposal:
    """A row as the proposal it holds."""
    return StoredProposal(
        id=row.id,
        proposal=Proposal(
            issue=row.issue,
            gap=row.gap,
            to=row.recipient,
            field=row.field,
            from_value=row.from_value,
            to_value=row.to_value,
            evidence=row.evidence,
            confidence=row.confidence,
            speaker=row.speaker or "",
            noted_by=row.noted_by or "",
            follows=row.follows or 0,
            choices=tuple(row.choices or ()),
        ),
        state=ProposalState(row.state),
        note=row.note,
        message_ts=row.message_ts,
        summary=row.summary,
    )


class ProposalService:
    def __init__(self, sessions: sessionmaker[Session], clock: Clock) -> None:
        self._sessions = sessions
        self._clock = clock

    def record(
        self, proposal: Proposal, *, actor: str = "detector", shadow: bool = False
    ) -> StoredProposal | None:
        """Store a new proposal. None means this one was raised before, whatever became of it.

        That includes a proposal the person rejected: nobody is asked the same
        thing twice. With `shadow` it is stored as found in shadow mode, where
        it stays: it is never sent.
        """
        mark = fingerprint(proposal, shadow=shadow)
        first = ProposalState.SHADOW if shadow else ProposalState.PENDING
        now = self._clock.now()
        with transaction(self._sessions) as session:
            existing = session.scalars(
                select(ProposalRow).where(ProposalRow.fingerprint == mark)
            ).first()
            if existing is not None:
                return None
            row = ProposalRow(
                fingerprint=mark,
                issue=proposal.issue,
                gap=proposal.gap,
                recipient=proposal.to,
                field=proposal.field,
                from_value=proposal.from_value,
                to_value=proposal.to_value,
                evidence=proposal.evidence,
                speaker=proposal.speaker or None,
                noted_by=proposal.noted_by or None,
                follows=proposal.follows or None,
                choices=list(proposal.choices) or None,
                confidence=proposal.confidence,
                state=first.value,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            session.add(
                EventRow(
                    at=now,
                    actor=actor,
                    kind="proposal.found",
                    subject=proposal.issue,
                    data={
                        "proposal": row.id,
                        "gap": proposal.gap,
                        "to": proposal.to,
                        "shadow": shadow,
                    },
                )
            )
            return stored_from(row)

    def get(self, proposal_id: int) -> StoredProposal:
        with self._sessions() as session:
            row = session.get(ProposalRow, proposal_id)
            if row is None:
                raise ProposalError(f"There is no proposal {proposal_id}.")
            return stored_from(row)

    def in_state(
        self,
        state: ProposalState,
        *,
        untouched_since: datetime | None = None,
        touched_since: datetime | None = None,
    ) -> list[StoredProposal]:
        """Proposals in one state, oldest first.

        With `untouched_since`, only those that have not changed since then.
        With `touched_since`, only those that have.
        """
        query = select(ProposalRow).where(ProposalRow.state == state.value)
        if untouched_since is not None:
            query = query.where(ProposalRow.updated_at <= untouched_since)
        if touched_since is not None:
            query = query.where(ProposalRow.updated_at >= touched_since)
        with self._sessions() as session:
            return [stored_from(row) for row in session.scalars(query.order_by(ProposalRow.id))]

    def about(self, recipient: str, issue: str, state: ProposalState) -> list[StoredProposal]:
        """One person's proposals about one ticket that are in this state, oldest first."""
        query = select(ProposalRow).where(
            ProposalRow.recipient == recipient,
            ProposalRow.issue == issue,
            ProposalRow.state == state.value,
        )
        with self._sessions() as session:
            return [stored_from(row) for row in session.scalars(query.order_by(ProposalRow.id))]

    def open_for(self, issue: str, field: str, to_value: str) -> bool:
        """Whether this change to this ticket is being asked about or carried out right now."""
        query = select(ProposalRow.id).where(
            ProposalRow.issue == issue,
            ProposalRow.field == field,
            ProposalRow.to_value == to_value,
            ProposalRow.state.in_([state.value for state in OPEN]),
        )
        with self._sessions() as session:
            return session.scalars(query).first() is not None

    def on_message(self, message_ts: str) -> list[StoredProposal]:
        """The proposals one message asks about, in the order they were found."""
        query = select(ProposalRow).where(ProposalRow.message_ts == message_ts)
        with self._sessions() as session:
            return [stored_from(row) for row in session.scalars(query.order_by(ProposalRow.id))]

    def unanswered(self, *, working_days: int) -> list[StoredProposal]:
        """Questions sent at least this many working days ago and still not answered."""
        now = self._clock.now()
        with self._sessions() as session:
            rows = session.scalars(
                select(ProposalRow)
                .where(ProposalRow.state == ProposalState.SENT.value)
                .order_by(ProposalRow.id)
            ).all()
            # A sent question changes again only when it is answered, so its
            # last change is the moment it was sent.
            return [
                stored_from(row)
                for row in rows
                if working_days_after(row.updated_at, working_days) <= now
            ]

    def move(
        self,
        proposal_id: int,
        to: ProposalState,
        *,
        actor: str,
        note: str | None = None,
        message_ts: str | None = None,
        summary: str | None = None,
        to_value: str | None = None,
    ) -> StoredProposal:
        """Move a proposal to its next state and record who did it.

        `to_value` replaces the suggested change, when the person asked picked
        another one. What was suggested first stays in the history.

        `message_ts` and `summary` record the message that asks about it, when
        it is sent. Two moves of the same proposal at the same moment, such as
        an answer and its question expiring, cannot both happen: the second is
        refused.
        """
        now = self._clock.now()
        with transaction(self._sessions) as session:
            row = session.get(ProposalRow, proposal_id)
            if row is None:
                raise ProposalError(f"There is no proposal {proposal_id}.")
            current = ProposalState(row.state)
            if to not in NEXT[current]:
                raise ProposalError(
                    f"Proposal {proposal_id} is {current.value} and cannot become {to.value}."
                )
            values: dict[str, object] = {"state": to.value, "updated_at": now}
            if note is not None:
                values["note"] = note
            if message_ts is not None:
                values["message_ts"] = message_ts
            if summary is not None:
                values["summary"] = summary
            data: dict[str, object] = {"proposal": row.id, "from": current.value}
            if to_value is not None and to_value != row.to_value:
                data["suggested"] = row.to_value
                data["chosen"] = to_value
                values["to_value"] = to_value
            # Write only if it is still in the state just read. Another thread
            # may have moved it since, and that move stands.
            done = session.execute(
                update(ProposalRow)
                .where(ProposalRow.id == proposal_id, ProposalRow.state == current.value)
                .values(values)
                .execution_options(synchronize_session=False)
            )
            if not getattr(done, "rowcount", 0):
                raise ProposalError(
                    f"Proposal {proposal_id} was moved by something else at the same moment, "
                    "so it was left as it is."
                )
            session.refresh(row)
            session.add(
                EventRow(
                    at=now,
                    actor=actor,
                    kind=f"proposal.{to.value}",
                    subject=row.issue,
                    data=data,
                )
            )
            session.flush()
            return stored_from(row)
