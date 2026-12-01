from __future__ import annotations

import importlib.util
import logging
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import pytest

from hygienebot import redaction
from hygienebot.redaction import EMAIL_REDACTED, REDACTED, RedactingFormatter, Redactor
from tests.samples import (
    LONG_SECRET,
    PERSONAL_EMAIL,
    RANDOM_SECRET,
    REDACTABLE,
    URL_WITH_PASSWORD,
)

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(("rule", "label", "value"), REDACTABLE, ids=[t[1] for t in REDACTABLE])
def test_credential_shaped_text_is_removed(rule: str, label: str, value: str) -> None:
    line = f"calling the API with {value} and carrying on"

    cleaned = Redactor().redact(line)

    assert value not in cleaned, label
    assert REDACTED in cleaned
    assert cleaned.endswith("and carrying on")


def test_the_redactor_knows_every_format_the_guard_knows() -> None:
    """The guard script must stay standalone, so the two lists are kept equal by this test."""
    spec = importlib.util.spec_from_file_location(
        "public_guard_for_redaction", ROOT / "scripts" / "public_guard.py"
    )
    assert spec is not None
    assert spec.loader is not None
    guard = importlib.util.module_from_spec(spec)
    sys.modules["public_guard_for_redaction"] = guard
    spec.loader.exec_module(guard)

    guard_patterns = {
        pattern.pattern for name, pattern in guard.TOKEN_RULES if name != "private-key"
    }

    assert {pattern.pattern for pattern in redaction.TOKEN_PATTERNS} == guard_patterns


def test_registered_values_are_removed_wherever_they_appear() -> None:
    redactor = Redactor()
    redactor.register(RANDOM_SECRET)

    cleaned = redactor.redact(f"first {RANDOM_SECRET}, then again {RANDOM_SECRET}.")

    assert RANDOM_SECRET not in cleaned
    assert cleaned.count(REDACTED) == 2


def test_a_registered_value_is_also_removed_in_percent_encoded_form() -> None:
    secret = "".join(["p4ss/w0rd+", "with=odd&chars"])
    redactor = Redactor()
    redactor.register(secret)

    cleaned = redactor.redact(f"GET /login?next={quote(secret, safe='')} failed")

    assert quote(secret, safe="") not in cleaned
    assert REDACTED in cleaned


def test_short_values_are_not_registered() -> None:
    redactor = Redactor()
    redactor.register("abc")
    assert redactor.redact("abc is too short to be a secret") == "abc is too short to be a secret"


@pytest.mark.parametrize(
    "line",
    [
        "Authorization: Bearer {secret}",
        '"Authorization": "Basic {secret}"',
        "{{'Authorization': 'Bearer {secret}'}}",
        "      - Basic {secret}",
        "Authorization: {secret}",
        "X-API-Key: {secret}",
        "Cookie: session={secret}",
        "GET https://api.example.com/v1?token={secret}&x=1",
        "curl -" + "u bot:{secret} https://api.example.com",
    ],
)
def test_secrets_in_headers_cookies_addresses_and_commands_are_removed(line: str) -> None:
    cleaned = Redactor().redact(line.format(secret=LONG_SECRET))

    assert LONG_SECRET not in cleaned
    assert REDACTED in cleaned


@pytest.mark.parametrize(
    "line",
    [
        "API_TOKEN={secret}",
        "export JIRA_API_TOKEN={secret} && ./run.sh",
        'api_key = "{secret}"',
        "client_secret: {secret}",
        "the service echoed {secret} back",
    ],
)
def test_generated_values_are_removed_even_when_the_bot_never_saw_them(line: str) -> None:
    cleaned = Redactor().redact(line.format(secret=LONG_SECRET))

    assert LONG_SECRET not in cleaned
    assert REDACTED in cleaned


@pytest.mark.parametrize(
    "line",
    [
        "Secret key: new key file",
        "Database schema: 0001 (current)",
        "Data directory: /srv/Hygienebot/Releases/2026-11-30T101500Z/data (kept between runs)",
        "connection.checked key=slack status=ok",
        "commit 3d3c42e5aac5ba805825da76410c181273ba90b1 is the pinned action",
    ],
)
def test_ordinary_report_lines_are_left_alone(line: str) -> None:
    assert Redactor().redact(line) == line


def test_a_password_inside_an_address_is_removed_and_the_rest_kept() -> None:
    cleaned = Redactor().redact(f"cloning {URL_WITH_PASSWORD}")

    assert RANDOM_SECRET not in cleaned
    assert "git.example.com/repo.git" in cleaned


def test_plain_prose_about_authentication_is_left_alone() -> None:
    line = "Use Basic authentication or a Bearer token, then press Test."

    assert Redactor().redact(line) == line


def test_email_addresses_are_removed() -> None:
    cleaned = Redactor().redact(f"Jira rejected the login for {PERSONAL_EMAIL}.")

    assert PERSONAL_EMAIL not in cleaned
    assert cleaned == f"Jira rejected the login for {EMAIL_REDACTED}."


def test_the_home_folder_is_written_as_a_tilde(tmp_path: Path) -> None:
    home = tmp_path / "people" / "jane"
    home.mkdir(parents=True)
    redactor = Redactor(home=home)
    inside = home / "AppData" / "hygienebot"

    for spelling in (str(inside), inside.as_posix()):
        cleaned = redactor.redact(f"data directory: {spelling}")
        assert "jane" not in cleaned
        assert cleaned.startswith("data directory: ~")


def test_log_lines_and_tracebacks_are_redacted() -> None:
    redactor = Redactor()
    redactor.register(RANDOM_SECRET)
    formatter = RedactingFormatter("%(levelname)s %(message)s", redactor)

    try:
        raise RuntimeError(f"upstream said no to {RANDOM_SECRET}")
    except RuntimeError:
        record = logging.LogRecord(
            name="test",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="request failed with token %s",
            args=(RANDOM_SECRET,),
            exc_info=sys.exc_info(),
        )

    line = formatter.format(record)

    assert RANDOM_SECRET not in line
    assert "request failed with token" in line
    assert "RuntimeError" in line


def _run(program: str) -> subprocess.CompletedProcess[str]:
    """Run a real process: hooks for warnings and uncaught errors only matter there."""
    return subprocess.run(  # noqa: S603
        [sys.executable, "-c", program], capture_output=True, text=True, check=False
    )


_SETUP = """
from hygienebot.redaction import REDACTOR, configure_logging

configure_logging()
secret = "".join(["q7Zr2", "LmX9v", "Tb4Kc", "8Wn1P"])
REDACTOR.register(secret)
"""


def test_a_warning_is_redacted_before_it_reaches_the_terminal() -> None:
    program = _SETUP + 'import warnings\nwarnings.warn("deprecated use of " + secret)\n'

    result = _run(program)

    assert result.returncode == 0
    assert "deprecated use of" in result.stderr
    assert RANDOM_SECRET[:20] not in result.stderr
    assert REDACTED in result.stderr


def test_an_uncaught_error_is_redacted_before_it_reaches_the_terminal() -> None:
    result = _run(_SETUP + 'raise RuntimeError("the service echoed " + secret)\n')

    assert result.returncode == 1
    assert "RuntimeError: the service echoed" in result.stderr
    assert RANDOM_SECRET[:20] not in result.stderr
    assert REDACTED in result.stderr
