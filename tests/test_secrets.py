from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select

from hygienebot.clock import FixedClock
from hygienebot.datahome import DataHome, migrate
from hygienebot.datahome.db import create_db_engine, create_session_factory
from hygienebot.datahome.models import SecretRow
from hygienebot.datahome.secrets import (
    KEY_CREATED,
    KEY_FROM_ENVIRONMENT,
    KEY_FROM_FILE,
    SecretKeyError,
    SecretStore,
    fingerprint,
    generate_key,
    load_or_create_key,
)
from hygienebot.redaction import REDACTED, redact
from tests.samples import RANDOM_SECRET


@pytest.fixture
def home(tmp_path: Path) -> DataHome:
    home = DataHome(tmp_path / "data")
    home.ensure()
    return home


@pytest.fixture
def store(home: DataHome, clock: FixedClock) -> Iterator[SecretStore]:
    engine = create_db_engine(home.db_path)
    migrate.upgrade(home, engine, clock)
    cipher, _ = load_or_create_key(home, None)
    try:
        yield SecretStore(create_session_factory(engine), cipher, clock)
    finally:
        engine.dispose()


def test_a_secret_round_trips(store: SecretStore) -> None:
    assert store.get("slack.bot_token") is None

    store.put("slack.bot_token", RANDOM_SECRET)

    assert store.get("slack.bot_token") == RANDOM_SECRET
    assert store.names() == ["slack.bot_token"]


def test_a_secret_can_be_replaced_and_deleted(store: SecretStore) -> None:
    store.put("jira.api_token", "first-value-000000")
    store.put("jira.api_token", RANDOM_SECRET)
    assert store.get("jira.api_token") == RANDOM_SECRET

    assert store.delete("jira.api_token") is True
    assert store.delete("jira.api_token") is False
    assert store.get("jira.api_token") is None


def test_the_database_file_never_holds_the_plain_value(home: DataHome, store: SecretStore) -> None:
    store.put("llm.api_key", RANDOM_SECRET)

    on_disk = b"".join(path.read_bytes() for path in home.root.glob("hygienebot.sqlite3*"))

    assert on_disk
    assert RANDOM_SECRET.encode() not in on_disk


def test_a_changed_key_is_reported_without_leaking_anything(
    home: DataHome, clock: FixedClock
) -> None:
    engine = create_db_engine(home.db_path)
    try:
        migrate.upgrade(home, engine, clock)
        sessions = create_session_factory(engine)
        SecretStore(sessions, Fernet(Fernet.generate_key()), clock).put("x.token", RANDOM_SECRET)

        other = SecretStore(sessions, Fernet(Fernet.generate_key()), clock)
        with pytest.raises(SecretKeyError) as caught:
            other.get("x.token")

        assert RANDOM_SECRET not in str(caught.value)
        assert "cannot be decrypted" in str(caught.value)
        with sessions() as session:
            assert session.scalars(select(SecretRow.name)).all() == ["x.token"]
    finally:
        engine.dispose()


def test_first_run_creates_a_key_file_and_later_runs_reuse_it(home: DataHome) -> None:
    cipher, source = load_or_create_key(home, None)
    assert source == KEY_CREATED
    assert home.key_path.is_file()

    again, source_again = load_or_create_key(home, None)
    assert source_again == KEY_FROM_FILE
    assert again.decrypt(cipher.encrypt(b"hello")) == b"hello"


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_the_key_file_is_private_to_its_owner(home: DataHome) -> None:
    load_or_create_key(home, None)
    assert stat.S_IMODE(home.key_path.stat().st_mode) == 0o600


def test_a_key_from_the_environment_wins_and_writes_no_file(home: DataHome) -> None:
    key = generate_key()

    cipher, source = load_or_create_key(home, SecretStr(key))

    assert source == KEY_FROM_ENVIRONMENT
    assert not home.key_path.exists()
    assert Fernet(key.encode()).decrypt(cipher.encrypt(b"hello")) == b"hello"


def test_a_malformed_key_is_refused_without_echoing_it(home: DataHome) -> None:
    with pytest.raises(SecretKeyError) as caught:
        load_or_create_key(home, SecretStr(RANDOM_SECRET))

    assert RANDOM_SECRET not in str(caught.value)
    assert "hygienebot new-key" in str(caught.value)


def test_values_that_pass_through_the_store_are_redacted_from_output(
    store: SecretStore,
) -> None:
    store.put("slack.app_token", RANDOM_SECRET)

    assert redact(f"debug: token is {RANDOM_SECRET}") == f"debug: token is {REDACTED}"


def test_fingerprint_identifies_a_secret_without_revealing_it() -> None:
    mark = fingerprint(RANDOM_SECRET)

    assert mark == fingerprint(RANDOM_SECRET)
    assert mark != fingerprint(RANDOM_SECRET + "x")
    assert mark.startswith("sha256:")
    assert len(mark) == len("sha256:") + 8
    assert RANDOM_SECRET not in mark
