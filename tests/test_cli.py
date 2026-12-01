from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from hygienebot import __version__
from hygienebot.cli import main
from hygienebot.demo import HELLO


def test_demo_check_boots_verifies_and_exits_cleanly(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["demo", "--check"]) == 0

    out = capsys.readouterr().out
    assert f"Hygiene Bot {__version__} (demo mode)" in out
    assert out.count("[OK]") == 3
    assert "Result: every required connection works." in out
    assert f"Direct message to You: {HELLO}" in out
    assert "temporary, removed on exit" in out


def test_doctor_can_check_the_demo(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor", "--demo"]) == 0
    assert "Result: every required connection works." in capsys.readouterr().out


def test_doctor_says_so_when_nothing_is_set_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HYGIENEBOT_DATA_DIR", str(tmp_path / "not-yet"))

    assert main(["doctor"]) == 1

    out = capsys.readouterr().out
    assert "not created yet" in out
    assert "hygienebot demo" in out
    assert not (tmp_path / "not-yet").exists()


def test_doctor_reports_missing_connections_without_showing_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("HYGIENEBOT_DATA_DIR", str(data_dir))
    monkeypatch.delenv("HYGIENEBOT_SECRET_KEY", raising=False)

    assert main(["doctor"]) == 1

    out = capsys.readouterr().out
    assert out.count("[MISSING]") == 3
    assert "Result: at least one required connection needs attention." in out
    assert "Secret key: new key file" in out
    key = (data_dir / "secret.key").read_text(encoding="ascii").strip()
    assert key
    assert key not in out


def test_a_data_directory_inside_a_repository_stops_with_a_clear_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "data").mkdir()
    monkeypatch.setenv("HYGIENEBOT_DATA_DIR", str(repo / "data"))

    assert main(["doctor"]) == 2

    captured = capsys.readouterr()
    assert "must live outside any repository" in captured.err
    assert list((repo / "data").iterdir()) == []


def test_new_key_prints_a_usable_key_and_says_it_is_a_secret(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["new-key"]) == 0

    captured = capsys.readouterr()
    key = captured.out.strip()
    assert Fernet(key.encode("ascii")).decrypt(Fernet(key.encode("ascii")).encrypt(b"x")) == b"x"
    assert "This is a secret" in captured.err
    assert key not in captured.err


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["--version"])

    assert stop.value.code == 0
    assert capsys.readouterr().out.strip() == f"hygienebot {__version__}"
