"""Checks on the repository itself, not on the bot."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
TRACKED_FOLDERS = ("src", "tests", "scripts", "docs", ".github", ".githooks")

pytestmark = pytest.mark.skipif(
    not (ROOT / ".git").exists(), reason="not running from a git checkout"
)


def _git(*args: str) -> str:
    result = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _load_guard() -> Any:
    spec = importlib.util.spec_from_file_location(
        "public_guard_for_repository", ROOT / "scripts" / "public_guard.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["public_guard_for_repository"] = module
    spec.loader.exec_module(module)
    return module


def test_this_repository_is_clean() -> None:
    """The guard, pointed at the real repository, must find nothing."""
    guard = _load_guard()

    findings, count = guard.scan_tree(ROOT, guard.load_private_terms(ROOT))

    assert count > 0
    assert [finding.render() for finding in findings] == []


def test_no_source_file_is_ignored_by_git() -> None:
    """An ignore rule once swallowed a source module.

    Tests passed locally, because the file was on disk, while a clone could not
    even import the package. Nothing under the folders we ship may be ignored.
    """
    listing = _git(
        "ls-files", "--others", "--ignored", "--exclude-standard", "--", *TRACKED_FOLDERS
    )
    ignored = [
        line
        for line in listing.splitlines()
        if "__pycache__" not in line and not line.endswith((".pyc", ".pyo"))
    ]

    assert ignored == []


def test_every_python_file_in_the_package_is_tracked_or_at_least_addable() -> None:
    """A source file must be tracked or show up as untracked. It must never be invisible."""
    visible = set(_git("ls-files", "--cached", "--others", "--exclude-standard").splitlines())
    on_disk = {
        path.relative_to(ROOT).as_posix()
        for folder in ("src", "tests", "scripts")
        for path in (ROOT / folder).rglob("*.py")
    }

    assert on_disk - visible == set()


@pytest.mark.skipif(bool(os.environ.get("CI")), reason="hooks are a local safeguard; CI scans")
def test_the_hooks_are_switched_on_in_this_clone() -> None:
    """A clone without the hooks commits and pushes unchecked, with no warning.

    If this fails, run: git config core.hooksPath .githooks
    """
    configured = subprocess.run(
        ["git", "config", "--get", "core.hooksPath"],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()

    assert configured == ".githooks", "run: git config core.hooksPath .githooks"
    for hook in ("pre-commit", "commit-msg", "pre-push"):
        assert (ROOT / ".githooks" / hook).is_file()
