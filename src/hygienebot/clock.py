"""Time as a dependency.

Every part of the bot that needs the time asks a clock for it, so tests can set
and advance time instead of waiting for staleness and expiry rules.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime:
        """Return the current time as a timezone-aware UTC datetime."""
        ...


def working_days_after(start: datetime, days: int) -> datetime:
    """The same time of day, `days` working days later. Saturday and Sunday do not count.

    Days are counted in UTC. Holidays and each person's own time zone are not known.
    """
    moment = start.astimezone(UTC)
    left = days
    while left > 0:
        moment += timedelta(days=1)
        if moment.weekday() < 5:
            left -= 1
    return moment


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FixedClock:
    """A clock that only moves when told to."""

    def __init__(self, start: datetime) -> None:
        if start.tzinfo is None:
            raise ValueError("FixedClock needs a timezone-aware start time")
        self._now = start.astimezone(UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> None:
        self._now += delta
