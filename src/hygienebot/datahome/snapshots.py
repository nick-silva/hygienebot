"""Point-in-time copies of the database file."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

_LABEL = re.compile(r"[^a-z0-9-]+")


def snapshot(db_path: Path, dest_dir: Path, label: str, now: datetime) -> Path:
    """Copy the live database to `dest_dir` and return the copy's path.

    Uses SQLite's backup API, which gives a consistent copy even while the
    database is in use.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_label = _LABEL.sub("-", label.lower()).strip("-") or "snapshot"
    dest = dest_dir / f"hygienebot-{now:%Y%m%dT%H%M%SZ}-{safe_label}.sqlite3"
    with closing(sqlite3.connect(db_path)) as source, closing(sqlite3.connect(dest)) as target:
        source.backup(target)
    return dest
