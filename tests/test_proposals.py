"""Proposals are stored once, move only through allowed states, and are never repeated."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import event, select

from hygienebot.clock import FixedClock, working_days_after
from hygienebot.datahome.models import EventRow
from hygienebot.detection import Proposal
from hygienebot.runtime import Runtime
from hygienebot.services.proposals import (
    NEXT,
    ProposalError,
    ProposalService,
    ProposalState,
    fingerprint,
)

DONE = Proposal(
    "ATL-12", "status_drift", "priya", "status", "In Progress", "Done", "ATL-12 is done", "high"
)


def test_a_new_proposal_is_stored_as_pending(demo_runtime: Runtime) -> None:
    stored = demo_runtime.proposals.record(DONE)
    assert stored is not None
    assert stored.proposal == DONE
    assert stored.state is ProposalState.PENDING
    assert demo_runtime.proposals.get(stored.id) == stored
    assert demo_runtime.proposals.in_state(ProposalState.PENDING) == [stored]


def test_the_same_proposal_is_never_raised_twice_even_after_a_no(demo_runtime: Runtime) -> None:
    proposals = demo_runtime.proposals
    stored = proposals.record(DONE)
    assert stored is not None
    # Different words and a different day, but the same ticket and the same change.
    again = replace(DONE, evidence="finished ATL-12 last night", confidence="medium")
    assert proposals.record(again) is None

    proposals.move(stored.id, ProposalState.SENT, actor="bot", message_ts="1.2")
    proposals.move(stored.id, ProposalState.REJECTED, actor="priya", note="Not merged yet")
    assert proposals.record(DONE) is None

    # A different change to the same ticket is a different proposal.
    review = replace(DONE, to_value="In Review")
    assert fingerprint(review) != fingerprint(DONE)
    assert proposals.record(review) is not None


def test_one_message_can_ask_about_several_proposals(demo_runtime: Runtime) -> None:
    proposals = demo_runtime.proposals
    first = proposals.record(DONE)
    second = proposals.record(replace(DONE, issue="ATL-13", speaker="sam"))
    elsewhere = proposals.record(replace(DONE, issue="ATL-14"))
    assert first is not None
    assert second is not None
    assert elsewhere is not None
    for stored, where, summary in (
        (first, "D1/1.0", "Retry imports"),
        (second, "D1/1.0", "Fix the dates"),
        (elsewhere, "D1/2.0", "Another"),
    ):
        proposals.move(
            stored.id, ProposalState.SENT, actor="bot", message_ts=where, summary=summary
        )

    together = proposals.on_message("D1/1.0")
    assert [stored.id for stored in together] == [first.id, second.id]
    assert [stored.summary for stored in together] == ["Retry imports", "Fix the dates"]
    # Whose words they are: not known for the first, and Sam's for the second.
    assert [stored.proposal.speaker for stored in together] == ["", "sam"]
    assert proposals.on_message("D1/9.0") == []


def test_a_proposal_moves_only_along_its_path(demo_runtime: Runtime) -> None:
    proposals = demo_runtime.proposals
    stored = proposals.record(DONE)
    assert stored is not None

    with pytest.raises(ProposalError, match="is pending and cannot become applied"):
        proposals.move(stored.id, ProposalState.APPLIED, actor="bot")

    sent = proposals.move(stored.id, ProposalState.SENT, actor="bot", message_ts="1700.01")
    assert sent.message_ts == "1700.01"
    proposals.move(stored.id, ProposalState.ACCEPTED, actor="priya")
    applied = proposals.move(stored.id, ProposalState.APPLIED, actor="bot")
    assert applied.state is ProposalState.APPLIED

    # A second click on Accept cannot apply the change twice.
    with pytest.raises(ProposalError, match="is applied and cannot become accepted"):
        proposals.move(stored.id, ProposalState.ACCEPTED, actor="priya")
    with pytest.raises(ProposalError, match="no proposal 999"):
        proposals.get(999)
    assert all(not NEXT[state] for state in (ProposalState.APPLIED, ProposalState.REJECTED))


def test_every_step_is_in_the_history(demo_runtime: Runtime) -> None:
    proposals = demo_runtime.proposals
    stored = proposals.record(DONE)
    assert stored is not None
    proposals.move(stored.id, ProposalState.SENT, actor="bot")
    proposals.move(stored.id, ProposalState.REJECTED, actor="priya", note="Not yet")

    with demo_runtime.sessions() as session:
        events = session.scalars(
            select(EventRow).where(EventRow.kind.like("proposal.%")).order_by(EventRow.id)
        ).all()
    assert [(event.kind, event.actor) for event in events] == [
        ("proposal.found", "detector"),
        ("proposal.sent", "bot"),
        ("proposal.rejected", "priya"),
    ]
    assert proposals.get(stored.id).note == "Not yet"


def test_working_days_skip_the_weekend_and_keep_the_time_of_day() -> None:
    def day(date: int, hour: int = 9) -> datetime:
        return datetime(2026, 1, date, hour, 0, tzinfo=UTC)  # 5 January 2026 is a Monday.

    assert working_days_after(day(5), 5) == day(12)  # Monday to Monday
    assert working_days_after(day(6, 15), 5) == day(13, 15)  # Tuesday to Tuesday
    assert working_days_after(day(9), 5) == day(16)  # Friday to Friday
    assert working_days_after(day(10), 5) == day(16)  # Saturday to Friday
    assert working_days_after(day(11), 5) == day(16)  # Sunday to Friday
    assert working_days_after(day(9), 1) == day(12)  # Friday to Monday
    assert working_days_after(day(9), 0) == day(9)
    # The days are counted in UTC, whatever zone the moment is written in.
    tokyo = day(9, 22).astimezone(timezone(timedelta(hours=9)))  # Saturday morning there
    assert working_days_after(tokyo, 1) == day(12, 22)


def test_a_question_is_overdue_after_five_working_days(
    demo_runtime: Runtime, clock: FixedClock
) -> None:
    proposals = demo_runtime.proposals
    asked = proposals.record(DONE)
    waiting = proposals.record(replace(DONE, issue="ATL-13"))
    assert asked is not None
    assert waiting is not None
    proposals.move(asked.id, ProposalState.SENT, actor="bot")  # Monday 09:00
    clock.advance(timedelta(days=1))
    proposals.move(waiting.id, ProposalState.SENT, actor="bot")  # Tuesday 09:00

    clock.advance(timedelta(days=5, hours=23, minutes=59))  # Monday 08:59
    assert proposals.unanswered(working_days=5) == []
    clock.advance(timedelta(minutes=1))
    assert [stored.id for stored in proposals.unanswered(working_days=5)] == [asked.id]
    clock.advance(timedelta(days=1))
    assert [stored.id for stored in proposals.unanswered(working_days=5)] == [
        asked.id,
        waiting.id,
    ]
    # Only a question still waiting for its answer can be overdue.
    proposals.move(asked.id, ProposalState.EXPIRED, actor="bot")
    assert [stored.id for stored in proposals.unanswered(working_days=5)] == [waiting.id]
    assert proposals.record(DONE) is None  # An expired question is not asked again.
    assert not NEXT[ProposalState.EXPIRED]


def test_two_moves_at_the_same_moment_cannot_both_happen(
    demo_runtime: Runtime, clock: FixedClock
) -> None:
    proposals = demo_runtime.proposals
    stored = proposals.record(DONE)
    assert stored is not None
    proposals.move(stored.id, ProposalState.SENT, actor="bot")
    elsewhere = ProposalService(demo_runtime.sessions, clock)
    raced = False

    def answer_first(_connection: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        # Between reading the proposal and writing it, the owner answers.
        nonlocal raced
        if not raced and statement.startswith("UPDATE proposals"):
            raced = True
            elsewhere.move(stored.id, ProposalState.ACCEPTED, actor="priya")

    event.listen(demo_runtime.engine, "before_cursor_execute", answer_first)
    try:
        with pytest.raises(ProposalError, match="moved by something else at the same moment"):
            proposals.move(stored.id, ProposalState.EXPIRED, actor="bot")
    finally:
        event.remove(demo_runtime.engine, "before_cursor_execute", answer_first)

    assert raced
    assert proposals.get(stored.id).state is ProposalState.ACCEPTED
    with demo_runtime.sessions() as session:
        kinds = session.scalars(
            select(EventRow.kind).where(EventRow.kind.like("proposal.%")).order_by(EventRow.id)
        ).all()
    assert kinds == ["proposal.found", "proposal.sent", "proposal.accepted"]
