"""SQLite access (DATA_ARCHITECTURE section 3, ADR-018).

One thread owns the only write connection and runs each operation as one transaction.
A second, read-only connection lives on its own thread.
"""

import asyncio
import logging
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TypeVar

from contextproof_agent.domain.errors import ConfigError
from contextproof_agent.store.migrate import apply_schema

T = TypeVar("T")
Operation = Callable[[sqlite3.Connection], T]
Hook = Operation[None]
BUSY_TIMEOUT_MS = 5000
Pragma = tuple[str, str | int, str | int]  # name, value to set, value expected back
READ_PRAGMAS: tuple[Pragma, ...] = (("busy_timeout", BUSY_TIMEOUT_MS, BUSY_TIMEOUT_MS),)
# recursive_triggers: without it REPLACE removes audit rows without firing the delete trigger.
WRITE_PRAGMAS: tuple[Pragma, ...] = (
    *READ_PRAGMAS,
    ("journal_mode", "WAL", "wal"),
    ("foreign_keys", "ON", 1),
    ("recursive_triggers", "ON", 1),
)

logger = logging.getLogger(__name__)


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _apply_pragmas(conn: sqlite3.Connection, pragmas: tuple[Pragma, ...]) -> None:
    """Set each pragma and read it back; refuse to run on a connection that ignored one."""
    for name, setting, expected in pragmas:
        conn.execute(f"PRAGMA {name}={setting}")
        actual = conn.execute(f"PRAGMA {name}").fetchone()[0]
        if actual != expected:
            conn.close()
            raise ConfigError("CPA_DB_PATH", f"PRAGMA {name} is {actual!r}, need {expected!r}")


def _open(path: Path, *, readonly: bool) -> sqlite3.Connection:
    target = f"{path.resolve().as_uri()}?mode=ro" if readonly else str(path)
    # isolation_level=None: autocommit, so every transaction is explicit.
    conn = sqlite3.connect(target, uri=readonly, isolation_level=None)
    conn.row_factory = sqlite3.Row
    _apply_pragmas(conn, READ_PRAGMAS if readonly else WRITE_PRAGMAS)
    return conn


class Database:
    def __init__(self, path: Path, now: Callable[[], str] = utc_now_iso) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.now = now
        self._wx = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db-write")
        self._rx = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db-read")
        self._w = self._wx.submit(_open, path, readonly=False).result()
        self._r = self._rx.submit(_open, path, readonly=True).result()

    def migrate(self) -> int:
        operation = partial(apply_schema, now=self.now())
        return self._wx.submit(self._run_tx, operation).result()

    def _run_tx(self, op: Operation[T]) -> T:
        """Executes on the write thread only. A failed COMMIT is rolled back too."""
        self._w.execute("BEGIN IMMEDIATE")
        try:
            result = op(self._w)
            self._w.execute("COMMIT")
        except BaseException:
            # SQLite may already have rolled back; a second ROLLBACK would hide the cause.
            if self._w.in_transaction:
                self._w.execute("ROLLBACK")
            raise
        return result

    async def write(self, op: Operation[T]) -> T:
        """Run `op` atomically. A cancelled caller waits for the transaction to finish."""
        future = asyncio.get_running_loop().run_in_executor(self._wx, self._run_tx, op)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            await asyncio.wait({future})
            if not future.cancelled() and (error := future.exception()):
                logger.warning("cancelled caller's write was rolled back: %r", error)
            raise

    async def read(self, op: Operation[T]) -> T:
        # Read-only, so cancellation cannot leave partial state.
        return await asyncio.get_running_loop().run_in_executor(self._rx, op, self._r)

    def close(self) -> None:
        for executor, conn in ((self._wx, self._w), (self._rx, self._r)):
            executor.submit(conn.close).result()
            executor.shutdown()
