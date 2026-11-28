"""Hash-chained audit log (DATA_ARCHITECTURE sections 2 to 5; THREAT_MODEL T12).

Every event hashes the previous event's hash, so one edited or deleted row breaks the chain.
A short prefix of a run's latest hash (the anchor) is posted outside the database.
"""

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from contextproof_agent.domain.errors import AuditWriteError
from contextproof_agent.domain.models import Actor, AuditEvent, FrozenModel
from contextproof_agent.security.redact import redact
from contextproof_agent.store.db import Database, Operation, T

GENESIS_HASH = "0" * 64
ANCHOR_CHARS = 12
SUBSCRIBER_QUEUE_SIZE = 1000
ANCHOR_PATTERN = re.compile(rf"audit: `([0-9a-f]{{{ANCHOR_CHARS}}})`")
HASHED_FIELDS = ("seq", "run_id", "ts", "actor", "type")

LAST_EVENT = "SELECT seq, hash FROM audit_events ORDER BY seq DESC LIMIT 1"
INSERT_EVENT = (
    "INSERT INTO audit_events (seq, run_id, ts, actor, type, payload_json, prev_hash, hash)"
    " VALUES (:seq, :run_id, :ts, :actor, :type, :payload_json, :prev_hash, :hash)"
)
ALL_EVENTS = "SELECT * FROM audit_events ORDER BY seq"
# A run's export range: contiguous, so interleaved global events are part of it.
RUN_EVENTS = (
    "SELECT * FROM audit_events WHERE seq BETWEEN"
    " (SELECT MIN(seq) FROM audit_events WHERE run_id = :run) AND"
    " (SELECT MAX(seq) FROM audit_events WHERE run_id = :run) ORDER BY seq"
)
EVENT_BEFORE = "SELECT * FROM audit_events WHERE seq < ? ORDER BY seq DESC LIMIT 1"
EVENT_AFTER = "SELECT * FROM audit_events WHERE seq > ? ORDER BY seq LIMIT 1"

logger = logging.getLogger(__name__)


class VerifyReport(FrozenModel):
    ok: bool
    events: int = 0
    first_bad_seq: int | None = None  # database check
    first_bad_line: int | None = None  # file check
    anchors_ok: bool = True
    anchors_checked: int = 0
    bodies_unchecked: int = 0  # posted bodies too large to have been stored


def canonical_json(value: object) -> str:
    """DATA_ARCHITECTURE section 2 encoding, shared by the writer and both verifiers."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def event_hash(prev_hash: str, fields: dict) -> str:
    """`fields` holds seq, run_id, ts, actor, type and payload."""
    return hashlib.sha256(f"{prev_hash}\n{canonical_json(fields)}".encode()).hexdigest()


def event_record(row: sqlite3.Row) -> dict:
    """A stored row in the shape of AuditEvent, without validating it."""
    record = {name: row[name] for name in (*HASHED_FIELDS, "prev_hash", "hash")}
    return record | {"payload": json.loads(row["payload_json"])}


def run_events(conn: sqlite3.Connection, run_id: str) -> list[sqlite3.Row]:
    return conn.execute(RUN_EVENTS, {"run": run_id}).fetchall()


def read_sync(db: Database, op: Operation[T]) -> T:
    """Run a read from synchronous code, whether or not an event loop is running."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, db.read(op)).result()


def _clean_text(text: str, secrets: Sequence[str]) -> str:
    # A lone surrogate cannot be stored or hashed; keep it visible as an escape.
    return redact(text, secrets).encode("utf-8", "backslashreplace").decode("utf-8")


def _redacted(value: object, secrets: Sequence[str]) -> object:
    if isinstance(value, str):
        return _clean_text(value, secrets)
    if isinstance(value, list):
        return [_redacted(item, secrets) for item in value]
    if not isinstance(value, dict):
        return value
    result: dict[str, object] = {}
    for key, item in value.items():
        name = base = _clean_text(key, secrets)
        copies = 1
        while name in result:  # two keys differing only in their secrets
            copies += 1
            name = f"{base} ({copies})"
        result[name] = _redacted(item, secrets)
    return result


def _recomputed_chain(rows: Sequence[sqlite3.Row], prev: str) -> tuple[list[str], int | None]:
    """Hashes rebuilt from stored content, and the first row that disagrees with them."""
    hashes: list[str] = []
    first_bad = None
    for row in rows:
        try:
            record = event_record(row)
            if canonical_json(record["payload"]) != row["payload_json"]:
                raise ValueError("payload is not stored as written")
            fields = {name: record[name] for name in (*HASHED_FIELDS, "payload")}
            digest = event_hash(prev, fields)
        except (ValueError, TypeError, RecursionError):
            digest = ""
        if first_bad is None and (row["prev_hash"], row["hash"]) != (prev, digest):
            first_bad = row["seq"]
        hashes.append(digest)
        prev = digest
    return hashes, first_bad


def _posted_anchors(conn: sqlite3.Connection, run_id: str | None) -> tuple[list[str | None], int]:
    """The footer anchor of every posted body (None: unreadable row), and unchecked bodies."""
    query = "SELECT params_json FROM actions WHERE ? IS NULL OR job_id = ?"
    anchors: list[str | None] = []
    unchecked = 0
    for row in conn.execute(query, (run_id, run_id)).fetchall():
        try:
            body = json.loads(row["params_json"]).get("body")
        except (ValueError, TypeError, AttributeError, RecursionError):
            anchors.append(None)
            continue
        if isinstance(body, dict):  # ActionStore keeps only a digest of very large values
            unchecked += 1
        elif isinstance(body, str):
            # Only the last match: text quoted earlier in a body is untrusted.
            anchors.extend(ANCHOR_PATTERN.findall(body)[-1:])
    return anchors, unchecked


def _verify_in(conn: sqlite3.Connection, run_id: str | None) -> VerifyReport:
    # Bodies first: every event an anchor refers to then already exists.
    anchors, unchecked = _posted_anchors(conn, run_id)
    rows = conn.execute(ALL_EVENTS).fetchall() if run_id is None else run_events(conn, run_id)
    before, after = [], []
    if rows:
        # One neighbour each side, so removing the run's first or last event shows.
        before = conn.execute(EVENT_BEFORE, (rows[0]["seq"],)).fetchall()
        after = conn.execute(EVENT_AFTER, (rows[-1]["seq"],)).fetchall()
    checked = [*before, *rows, *after]
    start = before[0]["prev_hash"] if before else GENESIS_HASH
    hashes, first_bad = _recomputed_chain(checked, start)
    in_range = hashes[len(before) : len(before) + len(rows)]
    prefixes = {digest[:ANCHOR_CHARS] for digest in in_range}
    anchors_ok = all(anchor in prefixes for anchor in anchors)
    # No events for a named run is never a pass.
    ok = first_bad is None and anchors_ok and (bool(rows) or run_id is None)
    return VerifyReport(
        ok=ok, events=len(rows), first_bad_seq=first_bad, anchors_ok=anchors_ok,
        anchors_checked=len(anchors), bodies_unchecked=unchecked,
    )  # fmt: skip


def verify_chain(db: Database, run_id: str | None = None) -> VerifyReport:
    """Recompute the chain over a run's contiguous range (or all of it) and check anchors."""
    return read_sync(db, partial(_verify_in, run_id=run_id))


class AuditLog:
    def __init__(self, db: Database, secrets: Sequence[str] = ()) -> None:
        self.db = db
        self.secrets = tuple(secrets)
        self._subscribers: list[asyncio.Queue[AuditEvent]] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._publishing: set[asyncio.Task[None]] = set()
        self._published_seq = 0

    @property
    def events(self) -> list[AuditEvent]:
        """Every committed event, oldest first. Reads the whole table."""
        rows = read_sync(self.db, lambda conn: conn.execute(ALL_EVENTS).fetchall())
        return [AuditEvent(**event_record(row)) for row in rows]

    def append_in(
        self,
        conn: sqlite3.Connection,
        actor: Actor,
        type: str,
        payload: dict,
        run_id: str | None = None,
    ) -> AuditEvent:
        """Append inside the caller's transaction; the event commits or rolls back with it."""
        if not conn.in_transaction:
            raise AuditWriteError("audit append outside a transaction", type=type)
        try:
            event = self._insert(conn, actor, type, payload, run_id)
        except (sqlite3.Error, TypeError, ValueError, RecursionError) as err:
            raise AuditWriteError(f"cannot append audit event {type}", type=type) from err
        self._announce(event)
        return event

    async def append(
        self, actor: Actor, type: str, payload: dict, run_id: str | None = None
    ) -> AuditEvent:
        operation = partial(self.append_in, actor=actor, type=type, payload=payload, run_id=run_id)
        try:
            return await self.db.write(operation)
        except sqlite3.Error as err:  # BEGIN or COMMIT failed
            raise AuditWriteError(f"cannot commit audit event {type}", type=type) from err

    async def anchor(self, run_id: str) -> str:
        """First 12 hex characters of the run's latest event hash."""
        query = "SELECT hash FROM audit_events WHERE run_id = ? ORDER BY seq DESC LIMIT 1"
        row = await self.db.read(lambda conn: conn.execute(query, (run_id,)).fetchone())
        if row is None:  # a made-up anchor would later read as tampering
            raise AuditWriteError(f"no audit events for run {run_id}", run_id=run_id)
        return row["hash"][:ANCHOR_CHARS]

    async def verify_chain(self, run_id: str | None = None) -> VerifyReport:
        return await self.db.read(partial(_verify_in, run_id=run_id))

    def subscribe(self) -> asyncio.Queue[AuditEvent]:
        """Committed events from now on. A subscriber whose queue fills up is dropped."""
        self._loop = asyncio.get_running_loop()
        queue: asyncio.Queue[AuditEvent] = asyncio.Queue(SUBSCRIBER_QUEUE_SIZE)
        self._subscribers.append(queue)
        return queue

    def _insert(
        self,
        conn: sqlite3.Connection,
        actor: Actor,
        type: str,
        payload: dict,
        run_id: str | None,
    ) -> AuditEvent:
        last = conn.execute(LAST_EVENT).fetchone()
        seq, prev_hash = (last["seq"] + 1, last["hash"]) if last else (1, GENESIS_HASH)
        # Round trip first: the hash must cover exactly what a reader will parse back.
        plain = json.loads(json.dumps(payload, allow_nan=False))
        fields = {
            "seq": seq, "run_id": run_id, "ts": self.db.now(), "actor": actor, "type": type,
            "payload": _redacted(plain, self.secrets),
        }  # fmt: skip
        event = AuditEvent(**fields, prev_hash=prev_hash, hash=event_hash(prev_hash, fields))
        row = event.model_dump(exclude={"payload"})
        conn.execute(INSERT_EVENT, row | {"payload_json": canonical_json(event.payload)})
        return event

    def _announce(self, event: AuditEvent) -> None:
        """Runs on the write thread before COMMIT: hand over to the subscribers' loop."""
        loop = self._loop
        if not self._subscribers or loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._start_publish, event)
        except RuntimeError:  # the loop closed in between; a write must not fail for that
            logger.debug("audit subscribers' event loop is closed")

    def _start_publish(self, event: AuditEvent) -> None:
        task = asyncio.ensure_future(self._publish_if_committed(event))
        self._publishing.add(task)
        task.add_done_callback(self._publishing.discard)

    async def _publish_if_committed(self, event: AuditEvent) -> None:
        query = "SELECT hash FROM audit_events WHERE seq = ?"
        try:
            # On the write thread this queues behind the appending transaction.
            row = await self.db.write(lambda c: c.execute(query, (event.seq,)).fetchone())
        except (sqlite3.Error, RuntimeError):
            logger.warning("audit event %d not sent to subscribers", event.seq, exc_info=True)
            return
        committed = row is not None and row["hash"] == event.hash
        # An identical retry of a rolled-back append must be delivered once.
        if not committed or event.seq <= self._published_seq:
            return
        self._published_seq = event.seq
        for queue in tuple(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                self._subscribers.remove(queue)
                logger.warning("dropped a slow audit subscriber at event %d", event.seq)
