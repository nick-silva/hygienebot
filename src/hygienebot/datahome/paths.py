"""Where each thing lives inside the data directory."""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from pathlib import Path

DB_FILE_NAME = "hygienebot.sqlite3"
KEY_FILE_NAME = "secret.key"


@dataclass(frozen=True)
class DataHome:
    root: Path

    @property
    def db_path(self) -> Path:
        return self.root / DB_FILE_NAME

    @property
    def snapshots_dir(self) -> Path:
        return self.root / "snapshots"

    @property
    def key_path(self) -> Path:
        return self.root / KEY_FILE_NAME

    def ensure(self) -> None:
        """Create the directory tree, readable by its owner only where the OS allows."""
        self.root.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir.mkdir(exist_ok=True)
        if os.name == "posix":
            with contextlib.suppress(OSError):
                self.root.chmod(0o700)
