"""Deterministic clock for tests."""

from datetime import UTC, datetime, timedelta


class FrozenClock:
    def __init__(self, start: str = "2026-11-28T09:00:00Z") -> None:
        self._now = datetime.fromisoformat(start)

    def __call__(self) -> str:
        return self._now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)
