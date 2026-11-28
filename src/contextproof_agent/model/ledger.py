"""Budget admission and the `model_calls` ledger (MPI sections 3 and 4, ADR-024).

A paid call is priced, then reserved in one write transaction (cap check and row together),
then settled on the same row. Admission is fail-closed: no price, no dispatch.
"""

import asyncio
import logging
import math
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import Settings
from contextproof_agent.domain.errors import BudgetExceeded, ModelPriceUnknown
from contextproof_agent.model.pricing import Price, cost_usd, estimate_usd, price_for
from contextproof_agent.model.provider import ModelUsage, Role
from contextproof_agent.store.db import Database

DATE_CHARS = len("YYYY-MM-DD")

RUN_SPEND = "SELECT COALESCE(SUM(cost_usd), 0) FROM model_calls WHERE job_id = ?"
DAY_SPEND = "SELECT COALESCE(SUM(cost_usd), 0) FROM model_calls WHERE substr(started_at, 1, ?) = ?"
INSERT_CALL = (
    "INSERT INTO model_calls (call_id, job_id, role, provider, model, request_hash,"
    " input_tokens, output_tokens, cost_usd, outcome, started_at, finished_at)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
# No outcome filter: the owner of a call settles it even if another startup relabelled it.
SETTLE_CALL = (
    "UPDATE model_calls SET provider = ?, model = ?, input_tokens = ?, output_tokens = ?,"
    " cost_usd = ?, outcome = ?, finished_at = ? WHERE call_id = ?"
)
RELEASE_CALL = (
    "UPDATE model_calls SET cost_usd = 0, outcome = 'cancelled', finished_at = ?"
    " WHERE call_id = ? AND outcome = 'reserved'"
)
SETTLE_STALE = (
    "UPDATE model_calls SET outcome = 'permanent_error', finished_at = ? WHERE outcome = 'reserved'"
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Call:
    """One model call as the ledger knows it. `model` is the requested model."""

    run_id: str
    role: Role
    provider: str
    model: str
    request_hash: str
    started_at: str
    call_id: str = field(default_factory=lambda: f"call_{uuid.uuid4().hex}")


def _columns(call: Call, usage: ModelUsage | None) -> tuple[str, str, int, int]:
    """Provider, answering model and tokens: from usage when there is any."""
    if usage is None:
        return call.provider, call.model, 0, 0
    return usage.provider, usage.model, usage.input_tokens, usage.output_tokens


def _insert(
    conn: sqlite3.Connection,
    call: Call,
    usage: ModelUsage | None,
    settled: tuple[str, float, str | None],
) -> None:
    outcome, cost, finished_at = settled
    provider, model, input_tokens, output_tokens = _columns(call, usage)
    conn.execute(
        INSERT_CALL,
        (call.call_id, call.run_id, call.role, provider, model, call.request_hash,
         input_tokens, output_tokens, cost, outcome, call.started_at, finished_at),
    )  # fmt: skip


class BudgetGuard:
    """Price check, run and UTC-day caps, reservation and settlement."""

    def __init__(self, db: Database, audit: AuditLog, settings: Settings) -> None:
        self.db = db
        self.audit = audit
        self.settings = settings

    async def check(
        self, run_id: str, prompt_chars: int, max_output_tokens: int, model: str
    ) -> None:
        """Would this call be admitted now? Reserves nothing; `reserve` is what holds budget."""
        price = self._price(model)
        if price is None:
            raise ModelPriceUnknown(model)
        estimate = estimate_usd(price, prompt_chars, max_output_tokens)
        refusal = await self.db.read(lambda conn: self._over_cap(conn, run_id, estimate))
        if refusal:
            await self._refuse(refusal, run_id)

    async def reserve(self, call: Call, prompt_chars: int, max_output_tokens: int) -> float:
        """Hold the estimate against both caps before dispatch and return it."""
        price = self._price(call.model)
        if price is None:
            await self.record(call, "price_unknown", None)
            await self._audit_unknown(call.model, call.run_id)
            raise ModelPriceUnknown(call.model)
        estimate = estimate_usd(price, prompt_chars, max_output_tokens)

        def admit(conn: sqlite3.Connection) -> dict | None:
            """One transaction, so two callers cannot both pass on the same headroom."""
            refusal = self._over_cap(conn, call.run_id, estimate)
            held = ("reserved", estimate, None)
            _insert(conn, call, None, ("budget_exceeded", 0.0, self.db.now()) if refusal else held)
            return refusal

        if refusal := await self.db.write(admit):
            await self._refuse(refusal, call.run_id)
        return estimate

    async def record(self, call: Call, outcome: str, usage: ModelUsage | None) -> None:
        """Insert a finished row that costs nothing (free provider, or never dispatched)."""
        settled = (outcome, 0.0, self.db.now())
        await self.db.write(lambda conn: _insert(conn, call, usage, settled))

    async def settle(
        self, call: Call, outcome: str, usage: ModelUsage | None, estimate: float
    ) -> None:
        """Replace a reservation with the actual cost; without usage the estimate stands."""
        cost, unpriced = self._actual_cost(call, usage, estimate)
        overflowed = not math.isfinite(cost)
        row = (
            *_columns(call, usage),
            max(estimate, usage.cost_usd) if overflowed else cost,
            outcome,
            self.db.now(),
            call.call_id,
        )
        await self.db.write(lambda conn: conn.execute(SETTLE_CALL, row))
        if unpriced:
            await self._audit_unknown(unpriced, call.run_id)
        if overflowed:
            await self.report_invalid(call.run_id, usage.model, ["cost_usd"])

    async def report_invalid(self, run_id: str, model: str, fields: list[str]) -> None:
        """Field names only: the bad values themselves must not reach the audit log."""
        payload = {"model": model, "fields": fields}
        await self.audit.append("model", "model.usage_invalid", payload, run_id)

    async def release(self, call: Call) -> None:
        """The call was refused or cancelled before dispatch: settle its reservation to 0."""
        row = (self.db.now(), call.call_id)
        await self.db.write(lambda conn: conn.execute(RELEASE_CALL, row))

    def _price(self, model: str) -> Price | None:
        return price_for(model, self.settings.extra_model_prices)

    def _actual_cost(
        self, call: Call, usage: ModelUsage | None, estimate: float
    ) -> tuple[float, str | None]:
        """(cost, answering model if it has no price). Never 0 for a dispatched call."""
        if usage is None:
            return estimate, None
        answered = self._price(usage.model)
        price = answered or self._price(call.model)
        computed = cost_usd(price, usage.input_tokens, usage.output_tokens)
        # `computed` first: a NaN reported by an adapter then never wins.
        spent = max(computed, usage.cost_usd)
        if answered is None:
            return max(spent, estimate), usage.model
        return (spent if spent > 0 else estimate), None

    def _over_cap(self, conn: sqlite3.Connection, run_id: str, estimate: float) -> dict | None:
        """The first cap this estimate would pass, counting open reservations."""
        today = self.db.now()[:DATE_CHARS]
        caps = (
            ("run", RUN_SPEND, (run_id,), self.settings.max_run_cost_usd),
            ("day", DAY_SPEND, (DATE_CHARS, today), self.settings.max_daily_cost_usd),
        )
        for scope, query, parameters, limit in caps:
            spent = conn.execute(query, parameters).fetchone()[0]
            if spent + estimate > limit:
                return {"scope": scope, "spent": spent, "limit": limit}
        return None

    async def _refuse(self, refusal: dict, run_id: str) -> None:
        await self.audit.append("system", "budget.exceeded", refusal, run_id)
        raise BudgetExceeded(f"{refusal['scope']} budget exceeded", **refusal)

    async def _audit_unknown(self, model: str, run_id: str) -> None:
        await self.audit.append("model", "model.price_unknown", {"model": model}, run_id)


async def _prepare(db: Database, audit: AuditLog, settings: Settings) -> int:
    row = (db.now(),)
    settled = await db.write(lambda conn: conn.execute(SETTLE_STALE, row).rowcount)
    if settled:
        logger.warning("settled %d stale model reservations at their estimate", settled)
    for model, (input_usd, output_usd) in settings.extra_model_prices.items():
        payload = {
            "model": model,
            "input_usd_per_mtok": input_usd,
            "output_usd_per_mtok": output_usd,
        }
        logger.info("owner price configured for model %s", model)
        await audit.append("system", "model.price_configured", payload)
    return settled


def prepare_ledger(db: Database, audit: AuditLog, settings: Settings) -> int:
    """Startup: settle reservations a crash left behind and audit owner prices.

    Synchronous for the composition root, on its own thread so it also works under a
    running event loop. Returns the number of rows settled.
    """
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _prepare(db, audit, settings)).result()
