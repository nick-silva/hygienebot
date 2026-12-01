"""Proposals are stored once, move only through allowed states, and are never repeated."""

from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import select

from hygienebot.datahome.models import EventRow
from hygienebot.detection import Proposal
from hygienebot.runtime import Runtime
from hygienebot.services.proposals import NEXT, ProposalError, ProposalState, fingerprint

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
