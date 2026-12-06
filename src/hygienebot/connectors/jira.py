"""Jira Cloud, through a small client for its REST API.

It signs in with an email and an API token. A token on an ordinary account
calls the site's own address. A scoped token, which a service account always
has, must call Atlassian's gateway with the site's cloud id, so the client
looks that id up once.
"""

from __future__ import annotations

from typing import Any

import httpx2

from hygienebot.connectors.base import Health
from hygienebot.ports import PortError, TrackerIssue, TrackerProject, TrackerUser

REQUEST_SECONDS = 30.0
CONNECT_SECONDS = 10.0
PAGE_SIZE = 50
MAX_PAGES = 40
GATEWAY = "https://api.atlassian.com/ex/jira"
ISSUE_FIELDS = ("summary", "status", "assignee", "issuetype")

FIX_NEW_LOGIN = (
    "Create a new API token for the bot account and run `hygienebot connect jira` again. "
    "Atlassian tokens expire within 365 days."
)
CHECK_SITE = "Check the site address. It looks like https://your-team.atlassian.net."


def quote_jql(value: str) -> str:
    """A value as a JQL string, so that nothing in it is read as JQL."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _issue(raw: object) -> TrackerIssue:
    data = _dict(raw)
    fields = _dict(data.get("fields"))
    status = _dict(fields.get("status"))
    kind = _dict(fields.get("issuetype"))
    assignee = _dict(fields.get("assignee"))
    return TrackerIssue(
        key=_text(data.get("key")),
        type=_text(kind.get("name")),
        summary=_text(fields.get("summary")),
        status=_text(status.get("name")),
        assignee_id=_text(assignee.get("accountId")) or None,
    )


class JiraTracker:
    def __init__(
        self,
        site_url: str,
        email: str,
        api_token: str,
        *,
        through_gateway: bool = False,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.site_url = site_url.rstrip("/")
        self._auth = httpx2.BasicAuth(email, api_token)
        self._through_gateway = through_gateway
        self._transport = transport
        self._base: str | None = None if through_gateway else self.site_url

    # --- the port --------------------------------------------------------------

    async def myself(self) -> TrackerUser:
        me = await self._get("/rest/api/3/myself")
        return TrackerUser(
            account_id=_text(me.get("accountId")), display_name=_text(me.get("displayName"))
        )

    async def list_projects(self) -> list[TrackerProject]:
        found: list[TrackerProject] = []
        start = 0
        for _page in range(MAX_PAGES):
            page = await self._get(
                "/rest/api/3/project/search", {"startAt": start, "maxResults": PAGE_SIZE}
            )
            values = _list(page.get("values"))
            found += [
                TrackerProject(key=_text(item.get("key")), name=_text(item.get("name")))
                for item in values
                if isinstance(item, dict)
            ]
            if page.get("isLast", True) or not values:
                break
            start += len(values)
        return sorted(found, key=lambda project: project.key)

    async def get_issue(self, key: str) -> TrackerIssue:
        raw = await self._get(f"/rest/api/3/issue/{key}", {"fields": ",".join(ISSUE_FIELDS)})
        return _issue(raw)

    async def search(
        self,
        *,
        project: str | None = None,
        status: str | None = None,
        assignee_id: str | None = None,
        exclude_done: bool = False,
    ) -> list[TrackerIssue]:
        clauses = [
            f"{name} = {quote_jql(value)}"
            for name, value in (("project", project), ("status", status), ("assignee", assignee_id))
            if value
        ]
        if not clauses:
            # Jira refuses a search with no limits, and the bot never needs one.
            raise PortError("A search needs a project, a status or an assignee.")
        if exclude_done:
            # The category, not a status name: a workflow may call it Done, Closed or Resolved.
            clauses.append("statusCategory != Done")
        jql = " AND ".join(clauses) + " ORDER BY key ASC"
        found: list[TrackerIssue] = []
        token: str | None = None
        for _page in range(MAX_PAGES):
            body: dict[str, Any] = {
                "jql": jql,
                "fields": list(ISSUE_FIELDS),
                "maxResults": PAGE_SIZE,
            }
            if token:
                body["nextPageToken"] = token
            page = await self._call("POST", "/rest/api/3/search/jql", json=body)
            issues = _list(page.get("issues"))
            found += [_issue(item) for item in issues]
            token = _text(page.get("nextPageToken")) or None
            if not token:
                break
        return found

    async def transitions(self, key: str) -> list[str]:
        raw = await self._get(f"/rest/api/3/issue/{key}/transitions")
        moves = _list(raw.get("transitions"))
        names = [
            _text(move["to"].get("name"))
            for move in moves
            if isinstance(move, dict) and isinstance(move.get("to"), dict)
        ]
        return [name for name in names if name]

    async def find_user(self, name: str) -> TrackerUser | None:
        """The one person on the site with exactly this display name, or None."""
        base = self._base or self.site_url
        try:
            async with httpx2.AsyncClient(
                transport=self._transport, timeout=REQUEST_SECONDS
            ) as client:
                base = await self._base_url(client)
                reply = await client.get(
                    f"{base}/rest/api/3/users/search", params={"maxResults": 200}, auth=self._auth
                )
            found = reply.json() if reply.status_code == 200 else []
        except (httpx2.HTTPError, ValueError) as error:
            raise PortError("Jira could not list the people on the site.") from error
        matches = [
            person
            for person in _list(found)
            if isinstance(person, dict) and _text(person.get("displayName")) == name
        ]
        if len(matches) != 1:
            return None
        return TrackerUser(account_id=_text(matches[0].get("accountId")), display_name=name)

    # --- writes ----------------------------------------------------------------

    async def move_issue(self, key: str, to_status: str) -> None:
        """Move an issue to a status its workflow allows, then confirm that it got there."""
        raw = await self._get(f"/rest/api/3/issue/{key}/transitions")
        move = next(
            (
                item
                for item in _list(raw.get("transitions"))
                if isinstance(item, dict) and _text(_dict(item.get("to")).get("name")) == to_status
            ),
            None,
        )
        if move is None:
            raise PortError(
                f"{key} cannot move to {to_status} from where it is now.",
                "Look at the issue in Jira. Its status may have changed already.",
            )
        await self._call(
            "POST",
            f"/rest/api/3/issue/{key}/transitions",
            json={"transition": {"id": _text(move.get("id"))}},
        )
        after = await self.get_issue(key)
        if after.status != to_status:
            raise PortError(f"Jira accepted the move, but {key} is still {after.status}.")

    async def add_comment(self, key: str, text: str) -> None:
        """Add a comment, one paragraph for each line.

        The text goes in as plain text nodes, so nothing in it is read as
        formatting or as a mention.
        """
        paragraphs = [
            {"type": "paragraph", "content": [{"type": "text", "text": line}]}
            for line in text.splitlines()
            if line.strip()
        ]
        if not paragraphs:
            raise PortError("A comment needs some words.")
        await self._call(
            "POST",
            f"/rest/api/3/issue/{key}/comment",
            json={"body": {"type": "doc", "version": 1, "content": paragraphs}},
        )

    async def create_issue(
        self, project: str, issue_type: str, summary: str, *, assignee_id: str | None = None
    ) -> str:
        """Create an issue and return its key. Used to set up a test team's tickets."""
        fields: dict[str, Any] = {
            "project": {"key": project},
            "issuetype": {"name": issue_type},
            "summary": summary,
        }
        if assignee_id:
            fields["assignee"] = {"accountId": assignee_id}
        created = await self._call("POST", "/rest/api/3/issue", json={"fields": fields})
        return _text(created.get("key"))

    # --- the health check ------------------------------------------------------

    async def check(self) -> Health:
        """Sign in, and count the projects the bot account can see."""
        try:
            me = await self.myself()
            projects = await self.list_projects()
        except PortError as error:
            return Health.failing(str(error), error.fix or FIX_NEW_LOGIN)
        if not me.account_id:
            # Without a valid login Jira can answer as an anonymous visitor.
            return Health.failing("Jira answered, but not as a signed-in account.", FIX_NEW_LOGIN)
        if not projects:
            return Health.failing(
                f"Signed in as {me.display_name}, but no project is visible to that account.",
                "Give the bot account access to the team's project, then test again.",
            )
        return Health.ok(f"Signed in as {me.display_name}. {len(projects)} project(s) visible.")

    # --- internals -------------------------------------------------------------

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self._call("GET", path, params=params)

    async def _base_url(self, client: httpx2.AsyncClient) -> str:
        if self._base is None:
            try:
                reply = await client.get(f"{self.site_url}/_edge/tenant_info")
                cloud_id = reply.json().get("cloudId") if reply.status_code == 200 else None
            except (httpx2.HTTPError, ValueError) as error:
                raise PortError(
                    "The Jira site did not say which cloud it is.", CHECK_SITE
                ) from error
            if not isinstance(cloud_id, str) or not cloud_id:
                raise PortError("The Jira site did not say which cloud it is.", CHECK_SITE)
            self._base = f"{GATEWAY}/{cloud_id}"
        return self._base

    async def _call(self, method: str, path: str, **request: Any) -> dict[str, Any]:
        try:
            async with httpx2.AsyncClient(
                transport=self._transport,
                timeout=httpx2.Timeout(REQUEST_SECONDS, connect=CONNECT_SECONDS),
                headers={"Accept": "application/json"},
            ) as client:
                base = await self._base_url(client)
                response = await client.request(method, base + path, auth=self._auth, **request)
        except httpx2.TimeoutException as error:
            raise PortError("Jira did not answer in time.", "Try again in a minute.") from error
        except httpx2.HTTPError as error:
            raise PortError(
                f"Jira could not be reached ({type(error).__name__}).", CHECK_SITE
            ) from error

        status = response.status_code
        if status == 401:
            if response.headers.get("X-Seraph-LoginReason", "").startswith("AUTHENTICATION_DENIED"):
                raise PortError(
                    "Jira is refusing sign-ins for this account after too many failed tries.",
                    "Sign in to Jira in a browser as the bot account to clear the check, "
                    "then test again.",
                )
            raise PortError("Jira rejected the email or the API token.", FIX_NEW_LOGIN)
        if status == 403:
            raise PortError(
                "The bot account is not allowed to do that in Jira.",
                "Give the bot account access to the team's project.",
            )
        if status == 404:
            raise PortError(
                "Jira has nothing at that address, or the bot account may not see it.",
                "Check the issue key, and the bot account's access to the project.",
            )
        if status == 429:
            wait = response.headers.get("Retry-After", "")
            after = f" for {wait} seconds" if wait.isdigit() else ""
            raise PortError(f"Jira asked the bot to slow down{after}.", "Try again later.")
        if status >= 400:
            raise PortError(f"Jira answered with status {status}.")
        if status == 204 or not response.content:
            return {}  # A change that Jira carried out, with nothing to say about it.
        try:
            data = response.json()
        except ValueError as error:
            raise PortError(
                "The address answered, but not the way Jira does.", CHECK_SITE
            ) from error
        if not isinstance(data, dict):
            raise PortError("The address answered, but not the way Jira does.", CHECK_SITE)
        return data
