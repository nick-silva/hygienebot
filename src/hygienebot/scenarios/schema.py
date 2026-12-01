"""Scenario file format, version 0.

The format is strict on purpose. A scenario that names a person, an issue or a
status that does not exist is rejected when it loads, so a typo cannot turn
into a test that silently proves nothing.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class GapType(StrEnum):
    STATUS_DRIFT = "status_drift"
    UNTRACKED_WORK = "untracked_work"
    UNRECORDED_BLOCKER = "unrecorded_blocker"
    DATE_OR_SCOPE_SLIP = "date_or_scope_slip"
    OWNERSHIP_CHANGE = "ownership_change"
    MISSING_REQUIRED_FIELD = "missing_required_field"
    STALE_ISSUE = "stale_issue"
    INCONSISTENT_HIERARCHY = "inconsistent_hierarchy"
    PROJECT_DRIFT = "project_drift"
    UNCOVERED_REQUIREMENT = "uncovered_requirement"
    CODE_DRIFT = "code_drift"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class Member(_Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    name: str = Field(min_length=1)
    role: Literal["engineer", "project_owner", "admin"] = "engineer"
    viewer: bool = False
    """The seat the person trying the demo sits in."""


class Team(_Strict):
    name: str = Field(min_length=1)
    workspace: str = Field(min_length=1)
    channel: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    members: list[Member] = Field(min_length=1)


class Project(_Strict):
    key: str = Field(pattern=r"^[A-Z][A-Z0-9]{1,9}$")
    name: str = Field(min_length=1)


class Issue(_Strict):
    key: str = Field(pattern=r"^[A-Z][A-Z0-9]{1,9}-[0-9]+$")
    type: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    status: str = Field(min_length=1)
    assignee: str | None = None


class Tracker(_Strict):
    project: Project
    workflow: dict[str, list[str]] = Field(min_length=1)
    """Each status, and the statuses an issue may move to from it."""
    issues: list[Issue] = Field(min_length=1)


class Message(_Strict):
    author: str
    day: int = Field(default=1, ge=1)
    text: str = Field(min_length=1)


class Chat(_Strict):
    messages: list[Message] = Field(min_length=1)


class Change(_Strict):
    field: Literal["status"]
    from_: str = Field(alias="from")
    to: str


class ExpectedProposal(_Strict):
    issue: str
    gap: GapType
    to: str
    """The member a correct bot asks."""
    change: Change
    evidence: str = Field(min_length=1)
    """A verbatim quote from one of the messages."""


class Expected(_Strict):
    proposals: list[ExpectedProposal] = Field(default_factory=list)
    quiet: list[str] = Field(default_factory=list)
    """Issues that are mentioned but must draw no proposal."""


class Scenario(_Strict):
    format: Literal[0]
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    team: Team
    tracker: Tracker
    chat: Chat
    expected: Expected

    @property
    def viewer(self) -> Member:
        return next(member for member in self.team.members if member.viewer)

    def member(self, member_id: str) -> Member:
        return next(member for member in self.team.members if member.id == member_id)

    def issue(self, key: str) -> Issue:
        return next(issue for issue in self.tracker.issues if issue.key == key)

    @model_validator(mode="after")
    def _check_references(self) -> Scenario:
        problems: list[str] = []
        member_ids = [member.id for member in self.team.members]
        if len(set(member_ids)) != len(member_ids):
            problems.append("member ids must be unique")
        viewers = [member.id for member in self.team.members if member.viewer]
        if len(viewers) != 1:
            problems.append(f"exactly one member must be the viewer, found {len(viewers)}")

        statuses = set(self.tracker.workflow)
        for status, targets in self.tracker.workflow.items():
            for target in targets:
                if target not in statuses:
                    problems.append(f"workflow moves {status} to unknown status {target}")

        issue_keys = [issue.key for issue in self.tracker.issues]
        if len(set(issue_keys)) != len(issue_keys):
            problems.append("issue keys must be unique")
        prefix = f"{self.tracker.project.key}-"
        for issue in self.tracker.issues:
            if not issue.key.startswith(prefix):
                problems.append(f"{issue.key} is not in project {self.tracker.project.key}")
            if issue.status not in statuses:
                problems.append(f"{issue.key} has unknown status {issue.status}")
            if issue.assignee is not None and issue.assignee not in member_ids:
                problems.append(f"{issue.key} is assigned to unknown member {issue.assignee}")

        for message in self.chat.messages:
            if message.author not in member_ids:
                problems.append(f"a message is written by unknown member {message.author}")

        issues = {issue.key: issue for issue in self.tracker.issues}
        proposed = set()
        for proposal in self.expected.proposals:
            current = issues.get(proposal.issue)
            if current is None:
                problems.append(f"an expected proposal names unknown issue {proposal.issue}")
                continue
            proposed.add(proposal.issue)
            if proposal.to not in member_ids:
                problems.append(f"the proposal for {proposal.issue} goes to unknown member")
            if proposal.change.from_ != current.status:
                problems.append(
                    f"the proposal for {proposal.issue} changes status from "
                    f"{proposal.change.from_}, but the issue is {current.status}"
                )
            elif proposal.change.to not in self.tracker.workflow.get(current.status, []):
                problems.append(
                    f"the workflow does not allow {proposal.issue} to move from "
                    f"{current.status} to {proposal.change.to}"
                )
            if not any(proposal.evidence in message.text for message in self.chat.messages):
                problems.append(
                    f"the evidence for {proposal.issue} is not a verbatim quote from any message"
                )

        for key in self.expected.quiet:
            if key not in issues:
                problems.append(f"quiet list names unknown issue {key}")
            if key in proposed:
                problems.append(f"{key} is in both the proposals and the quiet list")

        if problems:
            raise ValueError("; ".join(problems))
        return self
