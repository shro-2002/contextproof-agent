"""The reservation of the model call in progress (MPI section 3, ledger states).

An adapter calls these from inside `classify` or `verify`. Outside a metered paid call
they do nothing: there is no reservation to move.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace

from contextproof_agent.model.ledger import BudgetGuard, Call, new_call_id
from contextproof_agent.model.provider import ModelUsage
from contextproof_agent.model.usage import check_usage


@dataclass
class OpenCall:
    """`estimate` stands in for invalid usage; its cost is the amount held on `call`."""

    guard: BudgetGuard
    call: Call
    estimate: ModelUsage
    prompt_chars: int
    is_paid: bool
    is_closed: bool = False  # the row of `call` is already final


_open_call: ContextVar[OpenCall | None] = ContextVar("open_model_call", default=None)


@contextmanager
def tracking(current: OpenCall) -> Iterator[None]:
    token = _open_call.set(current)
    try:
        yield
    finally:
        _open_call.reset(token)


def _paid_call() -> OpenCall | None:
    current = _open_call.get()
    return current if current and current.is_paid else None


async def mark_dispatched() -> None:
    """Commit `dispatched=1`. Await it immediately before handing a request to the SDK.

    Raises ModelPermanentError if the reservation is no longer held: do not send.
    """
    if current := _paid_call():
        await current.guard.mark_sent(current.call)


async def close_call(
    current: OpenCall, outcome: str, reported: ModelUsage | None
) -> ModelUsage | None:
    """Check the usage, then finish the row. Only checked values reach the ledger."""
    usage, invalid = check_usage(reported, current.estimate)
    if current.is_closed:
        return usage
    if current.is_paid:
        await current.guard.settle(current.call, outcome, usage, current.estimate.cost_usd)
    else:
        await current.guard.record(current.call, outcome, usage)
    current.is_closed = True
    if invalid:
        await current.guard.report_invalid(current.call.run_id, usage.model, invalid)
    return usage


async def reserve_retry(model: str, previous: ModelUsage | None) -> None:
    """Settle the refused attempt with `previous` and hold budget for a retry on `model`.

    Await it before the retry, then `mark_dispatched()` again. The final result or error
    must report the retry's usage only. Raises BudgetExceeded (ModelPriceUnknown
    included) if the retry is not admitted: do not send.
    """
    current = _paid_call()
    if current is None:
        return
    await close_call(current, "refusal", previous)
    call = replace(
        current.call, model=model, call_id=new_call_id(), started_at=current.guard.db.now()
    )
    held = await current.guard.reserve(call, current.prompt_chars, current.estimate.output_tokens)
    current.call = call
    current.estimate = current.estimate.model_copy(update={"model": model, "cost_usd": held})
    current.is_closed = False
