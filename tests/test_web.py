from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from hygienebot.config import Settings
from hygienebot.demo import HELLO, start_demo
from hygienebot.runtime import Runtime, open_runtime
from hygienebot.web import create_app
from hygienebot.web.app import SECURITY_HEADERS


@pytest.fixture
def client(demo_runtime: Runtime) -> Iterator[TestClient]:
    asyncio.run(start_demo(demo_runtime))
    app = create_app(demo_runtime, allowed_hosts=["testserver"])
    with TestClient(app, follow_redirects=False) as client:
        yield client


def test_home_goes_to_connections(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 303
    assert response.headers["location"] == "/connections"


def test_connections_page_shows_each_connection_and_its_state(client: TestClient) -> None:
    response = client.get("/connections")

    assert response.status_code == 200
    page = response.text
    assert "All 3 required connections work." in page
    for title in ("Slack", "Jira Cloud", "Language model"):
        assert f"<h2>{title}</h2>" in page
    assert page.count("Working") == 3
    assert "Demo mode" in page
    assert "Last success" in page


def test_every_page_carries_the_security_headers(client: TestClient) -> None:
    for path in ("/connections", "/demo", "/healthz"):
        response = client.get(path)
        for name, value in SECURITY_HEADERS.items():
            assert response.headers[name] == value, (path, name)
        assert response.headers["cache-control"] == "no-store"

    assert "default-src 'self'" in SECURITY_HEADERS["Content-Security-Policy"]


def test_pages_load_nothing_from_other_sites(client: TestClient) -> None:
    for path in ("/connections", "/demo"):
        page = client.get(path).text
        assert "http://" not in page
        assert "https://" not in page
        assert "<script" not in page
        assert "style=" not in page


def test_the_stylesheet_is_served(client: TestClient) -> None:
    response = client.get("/static/app.css")

    assert response.status_code == 200
    assert "text/css" in response.headers["content-type"]


def test_the_test_button_reruns_a_check_and_shows_the_fix(
    client: TestClient, demo_runtime: Runtime
) -> None:
    assert demo_runtime.demo is not None
    demo_runtime.demo.chat.missing_scopes = ("im:write",)

    response = client.post("/connections/slack/test")
    assert response.status_code == 303
    assert response.headers["location"] == "/connections"

    page = client.get("/connections").text
    assert "2 of 3 required connections work." in page
    assert "Needs attention" in page
    assert "How to fix it:" in page
    assert "im:write" in page


def test_an_unknown_connection_is_not_found(client: TestClient) -> None:
    assert client.post("/connections/carrier-pigeon/test").status_code == 404


def test_a_form_post_from_another_site_is_refused(client: TestClient) -> None:
    foreign = client.post("/connections/slack/test", headers={"origin": "https://evil.example"})
    assert foreign.status_code == 403

    same = client.post("/connections/slack/test", headers={"origin": "http://testserver"})
    assert same.status_code == 303


def test_an_unexpected_host_name_is_refused(client: TestClient) -> None:
    response = client.get("/connections", headers={"host": "evil.example"})

    assert response.status_code == 400


def test_demo_page_shows_the_team_the_tracker_and_what_the_bot_sent(client: TestClient) -> None:
    response = client.get("/demo")

    assert response.status_code == 200
    page = response.text
    assert "Atlas team" in page
    assert "ATL-12 is done and merged" in page
    assert "Retry failed imports automatically" in page
    assert "Direct message to You" in page
    assert HELLO in page
    assert "Say nothing about <strong>ATL-15</strong>" in page


def test_text_from_chat_is_escaped_not_run(client: TestClient, demo_runtime: Runtime) -> None:
    assert demo_runtime.demo is not None
    demo_runtime.demo.chat.post_as("sam", "standup", "<script>alert('hi')</script> done")

    page = client.get("/demo").text

    assert "<script>" not in page
    assert "&lt;script&gt;" in page


def test_health_endpoint_reports_ok_then_degraded(
    client: TestClient, demo_runtime: Runtime
) -> None:
    assert client.get("/healthz").json()["status"] == "ok"

    assert demo_runtime.demo is not None
    demo_runtime.demo.tracker.token_expired = True
    client.post("/connections/jira/test")

    body = client.get("/healthz").json()
    assert body["status"] == "degraded"
    assert body["demo"] is True
    assert set(body) == {"status", "version", "demo"}


def test_demo_page_does_not_exist_outside_demo_mode(settings: Settings) -> None:
    runtime = open_runtime(settings)
    try:
        app = create_app(runtime, allowed_hosts=["testserver"])
        with TestClient(app, follow_redirects=False) as client:
            assert client.get("/demo").status_code == 404
            page = client.get("/connections")
            assert page.status_code == 200
            assert "0 of 3 required connections work." in page.text
            assert "Demo mode" not in page.text
            assert client.get("/healthz").json() == {
                "status": "degraded",
                "version": runtime_version(),
                "demo": False,
            }
    finally:
        runtime.close()


def runtime_version() -> str:
    from hygienebot import __version__

    return __version__
