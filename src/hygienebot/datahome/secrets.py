"""Encrypted storage for tokens and keys.

Secrets are encrypted before they reach the database. The key comes from the
HYGIENEBOT_SECRET_KEY environment variable, or from a key file in the data
directory that is created on first run. Nothing here ever logs or returns a
secret except `get`, and every value that passes through is registered with the
redactor so it cannot appear in a log line.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from hygienebot.clock import Clock
from hygienebot.datahome.db import transaction
from hygienebot.datahome.models import SecretRow
from hygienebot.datahome.paths import DataHome
from hygienebot.redaction import REDACTOR

KEY_FROM_ENVIRONMENT = "environment variable"
KEY_FROM_FILE = "key file"
KEY_CREATED = "new key file"


class SecretKeyError(Exception):
    """The encryption key is missing, malformed or does not match the stored secrets."""


def generate_key() -> str:
    """Return a new key, suitable for HYGIENEBOT_SECRET_KEY."""
    return Fernet.generate_key().decode("ascii")


def _fernet(raw: str, origin: str) -> Fernet:
    try:
        return Fernet(raw.strip().encode("ascii"))
    except (ValueError, UnicodeEncodeError) as error:
        raise SecretKeyError(
            f"The secret key from the {origin} is not a valid key. "
            "Generate one with `hygienebot new-key`."
        ) from error


def _write_private(path: Path, content: str) -> None:
    """Create a file that only its owner can read, failing if it already exists."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as handle:
        handle.write(content)


def load_or_create_key(home: DataHome, env_key: SecretStr | None) -> tuple[Fernet, str]:
    """Return the cipher and where its key came from."""
    if env_key is not None:
        raw = env_key.get_secret_value()
        REDACTOR.register(raw.strip())
        return _fernet(raw, KEY_FROM_ENVIRONMENT), KEY_FROM_ENVIRONMENT
    if home.key_path.exists():
        raw = home.key_path.read_text(encoding="ascii")
        REDACTOR.register(raw.strip())
        return _fernet(raw, KEY_FROM_FILE), KEY_FROM_FILE
    raw = generate_key()
    REDACTOR.register(raw)
    _write_private(home.key_path, raw + "\n")
    return _fernet(raw, KEY_CREATED), KEY_CREATED


def fingerprint(value: str) -> str:
    """A short, safe-to-show identifier for a secret value."""
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


class SecretStore:
    def __init__(self, sessions: sessionmaker[Session], cipher: Fernet, clock: Clock) -> None:
        self._sessions = sessions
        self._cipher = cipher
        self._clock = clock

    def put(self, name: str, value: str) -> None:
        REDACTOR.register(value)
        now = self._clock.now()
        ciphertext = self._cipher.encrypt(value.encode("utf-8"))
        with transaction(self._sessions) as session:
            row = session.get(SecretRow, name)
            if row is None:
                session.add(
                    SecretRow(name=name, ciphertext=ciphertext, created_at=now, updated_at=now)
                )
            else:
                row.ciphertext = ciphertext
                row.updated_at = now

    def get(self, name: str) -> str | None:
        with self._sessions() as session:
            row = session.get(SecretRow, name)
            if row is None:
                return None
            ciphertext = row.ciphertext
        try:
            value = self._cipher.decrypt(ciphertext).decode("utf-8")
        except InvalidToken as error:
            raise SecretKeyError(
                f"The stored secret '{name}' cannot be decrypted with the current key. "
                "The key has changed since it was saved. Restore the original key, "
                "or enter the secret again."
            ) from error
        REDACTOR.register(value)
        return value

    def delete(self, name: str) -> bool:
        with transaction(self._sessions) as session:
            row = session.get(SecretRow, name)
            if row is None:
                return False
            session.delete(row)
            return True

    def names(self) -> list[str]:
        with self._sessions() as session:
            return list(session.scalars(select(SecretRow.name).order_by(SecretRow.name)))
