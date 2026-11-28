"""Database. WP-01 in-memory stub; owner WP-02."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Database:
    def __init__(self, path: Path, now: Callable[[], str] = utc_now_iso) -> None:
        self.path = path
        self.now = now
        self.memory: dict[str, Any] = {}
        self._lock = asyncio.Lock()

    def migrate(self) -> int:
        return 0

    async def write(self, op: Callable[[Any], T]) -> T:
        async with self._lock:
            return op(None)

    async def read(self, op: Callable[[Any], T]) -> T:
        return op(None)

    def close(self) -> None:
        self.memory.clear()
