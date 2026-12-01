"""The guard that keeps secrets and personal details out of this public repository."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests.samples import (
    ASSIGNMENTS,
    HARMLESS,
    LONG_SECRET,
    PERSONAL,
    PERSONAL_EMAIL,
    RANDOM_SECRET,
    TOKENS,
    URL_WITH_PASSWORD,
)

ROOT = Path(__file__).resolve().parent.parent
NOREPLY = "12345+someone@users.noreply.github.com"


def _load_guard() -> Any:
    spec = importlib.util.spec_from_file_location(
        "public_guard", ROOT / "scripts" / "public_guard.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["public_guard"] = module
    spec.loader.exec_module(module)
    return module


guard = _load_guard()


def rules(line: str, *, python: bool = False) -> set[str]:
    return {rule for rule, _detail in guard.scan_line(line, python=python)}


def details(line: str, *, python: bool = False) -> str:
    return " | ".join(detail for _rule, detail in guard.scan_line(line, python=python))


# --- credentials ------------------------------------------------------------


@pytest.mark.parametrize(("rule", "label", "value"), TOKENS, ids=[t[1] for t in TOKENS])
def test_each_credential_format_is_caught_and_never_echoed(
    rule: str, label: str, value: str
) -> None:
    line = f"the value was {value} in the capture"

    assert rule in rules(line), label
    assert value not in details(line)


@pytest.mark.parametrize(("label", "line", "python"), ASSIGNMENTS, ids=[a[0] for a in ASSIGNMENTS])
def test_a_secret_is_caught_however_it_is_written(label: str, line: str, python: bool) -> None:
    assert rules(line, python=python), label
    for secret in (LONG_SECRET, RANDOM_SECRET):
        assert secret not in details(line, python=python)


def test_a_password_inside_an_address_is_caught() -> None:
    line = f"git clone {URL_WITH_PASSWORD}"

    assert "url-credentials" in rules(line)
    assert RANDOM_SECRET not in details(line)


def test_a_short_secret_is_never_shown_even_in_part() -> None:
    short = "".join(["t", "7", "Q"])
    line = "".join(["https://deploy:", short, "@git.example.com/repo.git"])

    assert "url-credentials" in rules(line)
    assert short not in details(line)
    assert guard.mask(short) == "(3 chars)"
    assert guard.mask("abcdefghij") == "abcd...(10 chars)"


@pytest.mark.parametrize("line", HARMLESS)
def test_placeholders_examples_and_plain_prose_are_left_alone(line: str) -> None:
    assert rules(line) == set()
    assert rules(line, python=True) == set()


def test_python_source_is_spared_the_unquoted_assignment_rule() -> None:
    """In Python a secret must be a quoted string, so `name = expression` is never one."""
    expression = "bot_token = SLACK_SPEC.secret_fields[0]"
    unquoted = f"API_TOKEN={LONG_SECRET}"

    assert rules(expression, python=True) == set()
    assert "secret-assignment" in rules(unquoted)
    assert "secret-assignment" not in rules(unquoted, python=True)
    assert guard.is_python("src/app/settings.py")
    assert not guard.is_python("deploy/.env.example")


# --- personal details -------------------------------------------------------


@pytest.mark.parametrize(("rule", "label", "line"), PERSONAL, ids=[p[1] for p in PERSONAL])
def test_personal_details_are_caught(rule: str, label: str, line: str) -> None:
    assert rule in rules(line), label


def test_an_email_finding_does_not_repeat_the_address_or_its_domain() -> None:
    text = details(f"contact {PERSONAL_EMAIL}")

    assert text == "an email address"


# --- pragma, private terms and long lines -----------------------------------


def test_the_allow_pragma_skips_content_rules_but_never_private_terms() -> None:
    line = f"token {TOKENS[0][2]}  # public-guard: allow"

    assert guard.scan_line(line) == []
    private = guard.scan_text(f"{line} from Project Nightjar", "notes.md", ["project nightjar"])
    assert [finding.rule for finding in private] == ["private-term"]
    assert "nightjar" not in private[0].detail.lower()


def test_private_terms_match_whatever_the_case() -> None:
    findings = guard.scan_text("first line\nDeployed on NIGHTJAR-01\n", "notes.md", ["nightjar"])

    assert [(finding.where, finding.rule) for finding in findings] == [
        ("notes.md:2", "private-term")
    ]


def test_a_line_too_long_to_review_is_refused_not_skipped() -> None:
    line = "a-" * (guard.MAX_LINE_CHARS // 2 + 1)

    findings = guard.scan_text(line, "big.svg")

    assert [finding.rule for finding in findings] == ["long-line"]


def test_scanning_stays_fast_on_hostile_input() -> None:
    """Separator-heavy runs once made two patterns take time quadratic in the line length."""
    nasty = [
        "a-" * 9_000,
        "a." * 9_000,
        "k_e_y-" * 3_000,
        "http." * 3_500 + "://x",
        "x@" * 9_000,
    ]

    started = time.perf_counter()
    for line in nasty:
        guard.scan_line(line)
    elapsed = time.perf_counter() - started

    assert elapsed < 2.0, f"scanning took {elapsed:.1f}s"


# --- file rules -------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        "deploy/.env.production",
        "data/hygienebot.sqlite3",
        "data/hygienebot.sqlite3-wal",
        "secret.key",
        "certs/server.pem",
        "captures/session.har",
        "debug.log",
        "config/credentials-prod.json",
        "config/secrets.yaml",
        ".claude/settings.local.json",
    ],
)
def test_risky_files_are_refused_by_name(path: str) -> None:
    assert [rule for rule, _detail in guard.check_file_name(path)] == ["forbidden-file"]


@pytest.mark.parametrize(
    "path", [".env.example", "docs/img/demo.png", "src/hygienebot/datahome/secrets.py"]
)
def test_ordinary_files_pass_the_name_check(path: str) -> None:
    assert guard.check_file_name(path) == []


def test_binary_and_oversized_files_are_refused() -> None:
    binary = guard.scan_blob("tools/helper.bin", b"\x00\x01\x02", "tools/helper.bin", [])
    assert [finding.rule for finding in binary] == ["binary-file"]

    image = guard.scan_blob("docs/img/demo.png", b"\x89PNG\x00\x00", "docs/img/demo.png", [])
    assert image == []

    huge = guard.scan_blob("big.txt", b"a" * (guard.MAX_FILE_BYTES + 1), "big.txt", [])
    assert [finding.rule for finding in huge] == ["large-file"]


def test_an_image_is_still_checked_by_name() -> None:
    findings = guard.scan_blob(
        "docs/img/nightjar-board.png", b"\x89PNG\x00", "docs/img/nightjar-board.png", ["nightjar"]
    )

    assert [finding.rule for finding in findings] == ["private-term"]


# --- identity ---------------------------------------------------------------


def test_only_noreply_identities_may_commit() -> None:
    assert guard.identity_findings("next commit", "author", NOREPLY) == []
    assert guard.identity_findings("commit abc", "committer", "noreply@github.com") == []

    personal = guard.identity_findings("next commit", "author", PERSONAL_EMAIL)
    assert [finding.rule for finding in personal] == ["commit-identity"]
    assert PERSONAL_EMAIL.split("@")[1] not in personal[0].detail


# --- against real git repositories ------------------------------------------


def _git(repo: Path, *args: str, email: str = NOREPLY) -> str:
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test Person",
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": "Test Person",
        "GIT_COMMITTER_EMAIL": email,
    }
    result = subprocess.run(  # noqa: S603
        ["git", "-c", "core.autocrlf=false", *args],  # noqa: S607
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _commit(repo: Path, name: str, text: str, message: str, *, email: str = NOREPLY) -> str:
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    _git(repo, "add", "--", name)
    _git(repo, "commit", "-q", "-m", message, email=email)
    return _git(repo, "rev-parse", "HEAD")


def _history(repo: Path) -> list[Any]:
    return [
        finding for sha in guard.all_commits(repo) for finding in guard.scan_commit(repo, sha, [])
    ]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, "README.md", "# Sample\n", "Start")
    return repo


def test_staged_secrets_are_caught_before_the_commit(repo: Path) -> None:
    (repo / "settings.py").write_text(f'TOKEN = "{TOKENS[0][2]}"\n', encoding="utf-8")
    (repo / ".env").write_text("PLACEHOLDER=1\n", encoding="utf-8")
    _git(repo, "add", "settings.py", ".env")

    findings = guard.scan_staged(repo, [])

    assert {(finding.where, finding.rule) for finding in findings} >= {
        ("settings.py:1", "slack-token"),
        (".env", "forbidden-file"),
    }


def test_the_staged_version_is_scanned_not_the_working_copy(repo: Path) -> None:
    path = repo / "notes.txt"
    path.write_text(f"key {TOKENS[9][2]}\n", encoding="utf-8")
    _git(repo, "add", "notes.txt")
    path.write_text("nothing to see\n", encoding="utf-8")

    assert "anthropic-key" in {finding.rule for finding in guard.scan_staged(repo, [])}


def test_a_secret_stays_caught_in_history_after_it_is_deleted(repo: Path) -> None:
    _commit(repo, "notes.txt", f"key {TOKENS[9][2]}\n", "Add notes")
    _git(repo, "rm", "-q", "notes.txt")
    _git(repo, "commit", "-q", "-m", "Remove notes")

    tree_findings, _count = guard.scan_tree(repo, [])
    history = _history(repo)

    assert tree_findings == []
    assert "anthropic-key" in {finding.rule for finding in history}
    assert all(TOKENS[9][2] not in finding.render() for finding in history)


def test_an_added_line_that_looks_like_a_diff_header_is_still_scanned(repo: Path) -> None:
    """A line starting with `++ ` shows up in a diff as `+++ `, like a file header."""
    _commit(repo, "notes.txt", f"++ contact {PERSONAL_EMAIL}\n", "Add notes")
    _commit(repo, "notes.txt", "nothing here\n", "Tidy notes")

    assert "email-address" in {finding.rule for finding in _history(repo)}


def test_file_names_are_checked_even_when_git_would_quote_them(repo: Path) -> None:
    sha = _commit(repo, "café notes/.env", "PLACEHOLDER=1\n", "Add settings")

    found = {finding.rule for finding in guard.scan_commit(repo, sha, [])}
    tree_found = {finding.rule for finding in guard.scan_tree_at(repo, sha, [])[0]}

    assert "forbidden-file" in found
    assert "forbidden-file" in tree_found


def test_commit_messages_and_personal_identities_are_checked(repo: Path) -> None:
    sha = _commit(repo, "a.txt", "a\n", f"Ask {PERSONAL_EMAIL} about this", email=PERSONAL_EMAIL)

    found = {finding.rule for finding in guard.scan_commit(repo, sha, [])}

    assert found == {"commit-identity", "email-address"}


def test_a_commit_tree_is_scanned_as_committed_not_as_on_disk(repo: Path) -> None:
    sha = _commit(repo, "notes.txt", f"key {TOKENS[9][2]}\n", "Add notes")
    (repo / "notes.txt").write_text("cleaned up locally, never committed\n", encoding="utf-8")

    findings, count = guard.scan_tree_at(repo, sha, [])

    assert count == 2
    assert "anthropic-key" in {finding.rule for finding in findings}


def test_annotated_tag_messages_are_scanned(repo: Path) -> None:
    _git(repo, "tag", "-a", "v0.1", "-m", f"Release notes: ask {PERSONAL_EMAIL}")
    _git(repo, "tag", "lightweight")

    findings, count = guard.scan_tags(repo, [])

    assert count == 1
    assert {finding.rule for finding in findings} == {"email-address"}
    assert findings[0].where.startswith("tag v0.1 message")


def test_comment_lines_in_a_commit_message_are_scanned(tmp_path: Path) -> None:
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text(f"Fix the importer\n\n# ask {PERSONAL_EMAIL}\n", encoding="utf-8")

    assert [finding.rule for finding in guard.scan_message_file(message, [])] == ["email-address"]


def test_a_clean_repository_passes_every_mode(repo: Path) -> None:
    head = _git(repo, "rev-parse", "HEAD")

    assert guard.scan_tree(repo, []) == ([], 1)
    assert guard.scan_tree_at(repo, head, []) == ([], 1)
    assert guard.scan_tags(repo, []) == ([], 0)
    assert _history(repo) == []
    assert guard.scan_staged(repo, []) == []


# --- the local denylist -----------------------------------------------------


def test_private_terms_load_from_the_untracked_denylist(repo: Path) -> None:
    info = repo / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "public-guard-denylist").write_text(
        "# local only\nProject Nightjar\n\n", encoding="utf-8"
    )

    assert guard.load_private_terms(repo) == ["project nightjar"]


def test_private_terms_also_apply_in_a_linked_worktree(repo: Path, tmp_path: Path) -> None:
    info = repo / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "public-guard-denylist").write_text("Project Nightjar\n", encoding="utf-8")
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", str(linked), "-b", "side")

    assert guard.load_private_terms(linked) == ["project nightjar"]


def test_a_denylist_in_the_wrong_encoding_stops_the_guard(repo: Path) -> None:
    """A UTF-16 file would load as terms that never match, which looks like a pass."""
    info = repo / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "public-guard-denylist").write_bytes("Project Nightjar\n".encode("utf-16"))

    with pytest.raises(guard.GuardError, match="not UTF-8"):
        guard.load_private_terms(repo)


def test_a_missing_denylist_named_by_the_environment_stops_the_guard(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PUBLIC_GUARD_DENYLIST", str(tmp_path / "missing.txt"))

    with pytest.raises(guard.GuardError, match="does not exist"):
        guard.load_private_terms(repo)


# --- the command itself -----------------------------------------------------


def test_the_command_fails_closed_when_it_cannot_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))

    assert guard.main(["--all"]) == 2
    assert "could not run, so nothing was checked" in capsys.readouterr().err


def test_the_command_reports_what_it_scanned(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(repo)
    monkeypatch.delenv("PUBLIC_GUARD_DENYLIST", raising=False)

    assert guard.main(["--all", "--history"]) == 0

    out = capsys.readouterr().out
    assert "public guard: clean" in out
    assert "1 commit(s)" in out
    assert "0 annotated tag(s)" in out
    assert "1 tracked file(s)" in out
    assert "0 private term(s) loaded" in out


def test_the_command_fails_on_a_finding_without_printing_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, "notes.txt", f"key {TOKENS[9][2]}\n", "Add notes")
    monkeypatch.chdir(repo)
    monkeypatch.delenv("PUBLIC_GUARD_DENYLIST", raising=False)

    assert guard.main(["--all"]) == 1

    captured = capsys.readouterr()
    assert "[anthropic-key]" in captured.err
    assert TOKENS[9][2] not in captured.err + captured.out
