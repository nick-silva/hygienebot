"""An issue tracker held in memory."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from hygienebot.connectors.base import Health
from hygienebot.ports import PortError, TrackerIssue, TrackerProject, TrackerUser


class FakeTracker:
    """Stands in for Jira: projects, issues and a workflow of allowed moves.

    `done_statuses` are the statuses in the Done category, the ones that count
    as finished.
    """

    def __init__(
        self,
        projects: Iterable[TrackerProject] = (),
        issues: Iterable[TrackerIssue] = (),
        workflow: Mapping[str, Sequence[str]] | None = None,
        *,
        done_statuses: Iterable[str] = ("Done",),
        bot_name: str = "Hygiene Bot",
        token_expired: bool = False,
    ) -> None:
        self.projects: dict[str, TrackerProject] = {project.key: project for project in projects}
        self.issues: dict[str, TrackerIssue] = {issue.key: issue for issue in issues}
        self.workflow: dict[str, tuple[str, ...]] = {
            status: tuple(targets) for status, targets in (workflow or {}).items()
        }
        self.done_statuses = frozenset(done_statuses)
        self.bot_name = bot_name
        self.token_expired = token_expired
        self.comments: dict[str, list[str]] = {}

    def _require_login(self) -> None:
        if self.token_expired:
            raise PortError("Jira rejected the API token.")

    async def myself(self) -> TrackerUser:
        self._require_login()
        return TrackerUser(account_id="bot", display_name=self.bot_name)

    async def list_projects(self) -> list[TrackerProject]:
        self._require_login()
        return sorted(self.projects.values(), key=lambda project: project.key)

    async def get_issue(self, key: str) -> TrackerIssue:
        self._require_login()
        try:
            return self.issues[key]
        except KeyError:
            raise PortError(f"Issue {key} does not exist or is not visible to the bot.") from None

    async def search(
        self,
        *,
        project: str | None = None,
        status: str | None = None,
        assignee_id: str | None = None,
        exclude_done: bool = False,
    ) -> list[TrackerIssue]:
        self._require_login()
        found = [
            issue
            for issue in self.issues.values()
            if (project is None or issue.key.startswith(f"{project}-"))
            and (status is None or issue.status == status)
            and (assignee_id is None or issue.assignee_id == assignee_id)
            and not (exclude_done and issue.status in self.done_statuses)
        ]
        return sorted(found, key=lambda issue: issue.key)

    async def transitions(self, key: str) -> list[str]:
        issue = await self.get_issue(key)
        return list(self.workflow.get(issue.status, ()))

    async def move_issue(self, key: str, to_status: str) -> None:
        issue = await self.get_issue(key)
        if to_status not in self.workflow.get(issue.status, ()):
            raise PortError(f"{key} cannot move to {to_status} from where it is now.")
        self.issues[key] = TrackerIssue(
            key=issue.key,
            type=issue.type,
            summary=issue.summary,
            status=to_status,
            assignee_id=issue.assignee_id,
        )

    async def add_comment(self, key: str, text: str) -> None:
        await self.get_issue(key)
        self.comments.setdefault(key, []).append(text)

    async def check(self) -> Health:
        try:
            me = await self.myself()
            projects = await self.list_projects()
        except PortError as error:
            return Health.failing(
                str(error),
                "Create a new API token for the bot account and enter it on the Connections "
                "page. Atlassian tokens expire within 365 days.",
            )
        return Health.ok(f"Signed in as {me.display_name}. {len(projects)} project(s) visible.")
