"""The Jira client, against scripted replies.

The reply shapes follow Atlassian's reference. The client has since been run
against a real site, where every read here behaved as these replies say.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx2
import pytest

from hygienebot.connectors.base import HealthStatus
from hygienebot.connectors.factory import Misconfigured, connectors_from_env, env_name
from hygienebot.connectors.jira import JiraTracker, quote_jql
from hygienebot.connectors.registry import default_registry
from hygienebot.ports import PortError

pytestmark = pytest.mark.anyio

SITE = "https://acme.example.com"
EMAIL = "bot@example.com"
SECRET = "stand-in-" + "0" * 16


def issue(key: str, status: str = "To Do", assignee: str | None = "a1") -> dict[str, Any]:
    return {
        "id": "10001",
        "key": key,
        "fields": {
            "summary": f"Work on {key}",
            "status": {"name": status, "statusCategory": {"key": "new"}},
            "assignee": {"accountId": assignee, "displayName": "Someone"} if assignee else None,
            "issuetype": {"name": "Task"},
        },
    }


class Site:
    """A scripted Jira site behind the HTTP client's mock transport."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.status = 200
        self.headers: dict[str, str] = {}
        self.projects = [{"key": "ZED", "name": "Zed"}, {"key": "ATL", "name": "Atlas"}]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/_edge/tenant_info":
            return httpx2.Response(200, json={"cloudId": "cloud-1"})
        if self.status != 200:
            return httpx2.Response(self.status, headers=self.headers, json={"errorMessages": []})
        path = path.removeprefix("/ex/jira/cloud-1")
        if path == "/rest/api/3/myself":
            return httpx2.Response(200, json={"accountId": "bot-1", "displayName": "Hygiene Bot"})
        if path == "/rest/api/3/project/search":
            start = int(request.url.params["startAt"])
            page = self.projects[start : start + 1]
            last = start + 1 >= len(self.projects)
            return httpx2.Response(200, json={"values": page, "isLast": last})
        if path == "/rest/api/3/search/jql":
            body = json.loads(request.content)
            if "nextPageToken" not in body:
                return httpx2.Response(
                    200, json={"issues": [issue("ATL-1")], "nextPageToken": "page-2"}
                )
            return httpx2.Response(200, json={"issues": [issue("ATL-2", "Done", None)]})
        if path == "/rest/api/3/issue/ATL-1/transitions":
            moves = [{"id": "11", "name": "Start", "to": {"name": "In Progress"}}, {"id": "12"}]
            return httpx2.Response(200, json={"transitions": moves})
        if path == "/rest/api/3/issue/ATL-1":
            return httpx2.Response(200, json=issue("ATL-1"))
        return httpx2.Response(404, json={"errorMessages": ["Issue does not exist"]})

    def tracker(self, **settings: Any) -> JiraTracker:
        return JiraTracker(SITE, EMAIL, SECRET, transport=httpx2.MockTransport(self), **settings)


async def test_every_call_signs_in_with_the_email_and_the_token() -> None:
    site = Site()
    me = await site.tracker().myself()
    assert (me.account_id, me.display_name) == ("bot-1", "Hygiene Bot")
    request = site.requests[0]
    assert str(request.url) == f"{SITE}/rest/api/3/myself"
    expected = base64.b64encode(f"{EMAIL}:{SECRET}".encode()).decode()
    assert request.headers["Authorization"] == f"Basic {expected}"


async def test_projects_are_read_page_by_page_and_sorted() -> None:
    site = Site()
    projects = await site.tracker().list_projects()
    assert [project.key for project in projects] == ["ATL", "ZED"]
    assert len(site.requests) == 2


async def test_an_issue_is_read_with_only_the_fields_the_bot_uses() -> None:
    site = Site()
    found = await site.tracker().get_issue("ATL-1")
    assert (found.key, found.type, found.status, found.assignee_id) == (
        "ATL-1",
        "Task",
        "To Do",
        "a1",
    )
    assert site.requests[0].url.params["fields"] == "summary,status,assignee,issuetype"


async def test_a_search_is_bounded_quoted_and_follows_page_tokens() -> None:
    site = Site()
    found = await site.tracker().search(project="ATL", status='Won\'t "Do"')
    assert [(item.key, item.assignee_id) for item in found] == [("ATL-1", "a1"), ("ATL-2", None)]
    first, second = (json.loads(request.content) for request in site.requests)
    assert first["jql"] == 'project = "ATL" AND status = "Won\'t \\"Do\\"" ORDER BY key ASC'
    assert second["nextPageToken"] == "page-2"
    assert quote_jql('a\\b"c') == '"a\\\\b\\"c"'

    with pytest.raises(PortError, match="needs a project"):
        await site.tracker().search()


async def test_a_search_can_leave_out_finished_issues_by_their_category() -> None:
    site = Site()
    await site.tracker().search(project="ATL", assignee_id="a1", exclude_done=True)
    first = json.loads(site.requests[0].content)
    assert first["jql"] == (
        'project = "ATL" AND assignee = "a1" AND statusCategory != Done ORDER BY key ASC'
    )

    # Leaving out finished issues does not bound a search by itself.
    with pytest.raises(PortError, match="needs a project"):
        await site.tracker().search(exclude_done=True)


async def test_transitions_are_the_statuses_an_issue_may_move_to() -> None:
    assert await Site().tracker().transitions("ATL-1") == ["In Progress"]


async def test_a_scoped_token_goes_through_the_gateway_with_the_cloud_id() -> None:
    site = Site()
    tracker = site.tracker(through_gateway=True)
    await tracker.myself()
    await tracker.myself()
    urls = [str(request.url) for request in site.requests]
    assert urls == [
        f"{SITE}/_edge/tenant_info",
        "https://api.atlassian.com/ex/jira/cloud-1/rest/api/3/myself",
        "https://api.atlassian.com/ex/jira/cloud-1/rest/api/3/myself",
    ]
    assert "Authorization" not in site.requests[0].headers


@pytest.mark.parametrize(
    ("status", "headers", "summary"),
    [
        (401, {}, "rejected the email or the API token"),
        (401, {"X-Seraph-LoginReason": "AUTHENTICATION_DENIED"}, "too many failed tries"),
        (403, {}, "not allowed"),
        (404, {}, "nothing at that address"),
        (429, {"Retry-After": "30"}, "slow down for 30 seconds"),
        (500, {}, "status 500"),
    ],
)
async def test_a_refusal_is_put_in_plain_words(
    status: int, headers: dict[str, str], summary: str
) -> None:
    site = Site()
    site.status, site.headers = status, headers
    with pytest.raises(PortError, match=summary) as caught:
        await site.tracker().myself()
    assert SECRET not in str(caught.value)


async def test_the_health_check() -> None:
    site = Site()
    health = await site.tracker().check()
    assert health.status is HealthStatus.OK
    assert health.summary == "Signed in as Hygiene Bot. 2 project(s) visible."

    site.projects = []
    health = await site.tracker().check()
    assert health.status is HealthStatus.FAILING
    assert "no project is visible" in health.summary

    site.status = 401
    health = await site.tracker().check()
    assert "rejected" in health.summary
    assert health.fix is not None
    assert "hygienebot connect jira" in health.fix


async def test_a_site_that_cannot_be_reached_or_is_not_jira() -> None:
    def down(_request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no")

    with pytest.raises(PortError, match="could not be reached"):
        await JiraTracker(SITE, EMAIL, SECRET, transport=httpx2.MockTransport(down)).myself()

    def other(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, text="<html>")

    with pytest.raises(PortError, match="not the way Jira does"):
        await JiraTracker(SITE, EMAIL, SECRET, transport=httpx2.MockTransport(other)).myself()


async def test_jira_is_built_from_its_settings() -> None:
    env = {
        env_name("jira", "site_url"): f"{SITE}/jira/",
        env_name("jira", "email"): EMAIL,
        env_name("jira", "api_token"): SECRET,
    }
    tracker = connectors_from_env(default_registry(), env)["jira"]
    assert isinstance(tracker, JiraTracker)
    assert tracker.site_url == SITE

    env[env_name("jira", "site_url")] = "http://acme.example.com"
    wrong = connectors_from_env(default_registry(), env)["jira"]
    assert isinstance(wrong, Misconfigured)
    assert "https address" in wrong.summary

    del env[env_name("jira", "api_token")]
    env[env_name("jira", "site_url")] = SITE
    missing = connectors_from_env(default_registry(), env)["jira"]
    assert isinstance(missing, Misconfigured)
    assert "missing its api token" in missing.summary


class Board:
    """A site that can create an issue and move it, for the two writes the client has."""

    def __init__(self, *, sticky: bool = False) -> None:
        self.status = "To Do"
        self.sticky = sticky
        self.posted: list[tuple[str, Any]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if request.method == "POST":
            body = json.loads(request.content)
            self.posted.append((path, body))
            if path == "/rest/api/3/issue":
                return httpx2.Response(201, json={"id": "10009", "key": "ATL-9"})
            if path.endswith("/comment"):
                return httpx2.Response(201, json={"id": "10100"})
            if not self.sticky:
                self.status = {"21": "In Progress", "31": "Done"}[body["transition"]["id"]]
            return httpx2.Response(204)
        if path.endswith("/transitions"):
            moves = [
                {"id": "21", "to": {"name": "In Progress"}},
                {"id": "31", "to": {"name": "Done"}},
            ]
            return httpx2.Response(200, json={"transitions": moves})
        return httpx2.Response(200, json=issue("ATL-9", self.status))

    def tracker(self) -> JiraTracker:
        return JiraTracker(SITE, EMAIL, SECRET, transport=httpx2.MockTransport(self))


async def test_an_issue_is_moved_by_its_transition_and_then_confirmed() -> None:
    board = Board()
    await board.tracker().move_issue("ATL-9", "Done")
    assert board.posted == [("/rest/api/3/issue/ATL-9/transitions", {"transition": {"id": "31"}})]
    assert board.status == "Done"

    with pytest.raises(PortError, match="cannot move to Blocked"):
        await board.tracker().move_issue("ATL-9", "Blocked")

    stuck = Board(sticky=True)
    with pytest.raises(PortError, match="is still To Do"):
        await stuck.tracker().move_issue("ATL-9", "Done")


async def test_an_issue_is_created_with_its_assignee() -> None:
    board = Board()
    key = await board.tracker().create_issue("ATL", "Task", "Write it down", assignee_id="a1")
    assert key == "ATL-9"
    assert board.posted[0][1] == {
        "fields": {
            "project": {"key": "ATL"},
            "issuetype": {"name": "Task"},
            "summary": "Write it down",
            "assignee": {"accountId": "a1"},
        }
    }


async def test_a_comment_is_added_as_plain_text() -> None:
    board = Board()
    words = "Moved from To Do to Done.\n\n[~accountid:a1] said: *done* <b>really</b>"
    await board.tracker().add_comment("ATL-9", words)

    # One paragraph a line, each a plain text node: no markup, no mention, no link.
    assert board.posted == [
        (
            "/rest/api/3/issue/ATL-9/comment",
            {
                "body": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [{"type": "text", "text": "Moved from To Do to Done."}],
                        },
                        {
                            "type": "paragraph",
                            "content": [
                                {
                                    "type": "text",
                                    "text": "[~accountid:a1] said: *done* <b>really</b>",
                                }
                            ],
                        },
                    ],
                }
            },
        )
    ]
    with pytest.raises(PortError, match="needs some words"):
        await board.tracker().add_comment("ATL-9", "  \n ")
    assert len(board.posted) == 1
