"""In-flight child-task registry (COMPONENT_DESIGN C10, ADR-019, ADR-024).

Only the child tasks created here are ever cancelled; the awaiting caller never is.
No child is admitted while the kill switch is engaged or the process is shutting down.
The one exception is `run_reconcile`, for read-only reconciliation while halting.
"""

import asyncio
import contextvars
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from contextproof_agent.domain.errors import ActionCancelled, ShutdownCancelled
from contextproof_agent.domain.models import FrozenModel

T = TypeVar("T")
ChildKind = Literal["forge_write", "model", "git"]
# Reads the persistent switch: (engaged, generation).
KillState = Callable[[], Awaitable[tuple[bool, int]]]
RECONCILE_TIMEOUT_S = 10


class PendingCall(FrozenModel):
    kind: ChildKind
    label: str


@dataclass(eq=False)  # identity semantics: two children with equal fields stay distinct
class _Child:
    kind: ChildKind
    label: str
    cancelled_as: ActionCancelled | None = None


_ENCLOSING: contextvars.ContextVar[_Child | None] = contextvars.ContextVar(
    "inflight_child", default=None
)
_RECONCILING: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "inflight_reconciling", default=None
)


class InFlightRegistry:
    def __init__(self, kill_state: KillState) -> None:
        self._kill_state = kill_state
        self._children: dict[_Child, asyncio.Task[Any]] = {}
        self._generation = 0  # last generation `cancel_all` handled
        self._closed_generation: int | None = None
        self._shutting_down = False
        self._reconciliations: set[object] = set()  # live `run_reconcile` calls

    async def run(self, kind: ChildKind, coro: Coroutine[Any, Any, T], *, label: str = "") -> T:
        """Await `coro` as a cancellable child task (directly if already inside one).

        A refused call closes `coro` unstarted and raises.
        """
        # A task that outlived its child or reconciliation inherits the variable
        # but is no longer covered.
        reading = kind == "git" and _RECONCILING.get() in self._reconciliations
        if reading or _ENCLOSING.get() in self._children:
            return await coro
        handled_before = self._generation
        try:
            engaged, generation = await self._kill_state()
        except BaseException:
            coro.close()  # an unknown switch state admits nothing
            raise
        if engaged:
            self._closed_generation = generation
        # Linearisation point: no `await` from this check until the child is registered.
        if refusal := self._refusal(kind, handled_before):
            coro.close()
            raise refusal
        child = _Child(kind, label)
        context = contextvars.copy_context()
        context.run(_ENCLOSING.set, child)
        task = asyncio.create_task(coro, context=context)
        self._children[child] = task
        return await self._join(child, task)

    async def run_reconcile(
        self, coro: Coroutine[Any, Any, T], *, timeout_s: float = RECONCILE_TIMEOUT_S
    ) -> T:
        """Await a read-only reconciliation, even while halting. Only `actions/reconcile.py`.

        No gate check and no registration, so a kill cannot cancel it; `git` reads made
        inside it pass too. Raises `TimeoutError` after `timeout_s`. Call it outside any
        child: cancelling an enclosing child still cancels it.
        """
        reconciliation = object()
        token = _RECONCILING.set(reconciliation)
        self._reconciliations.add(reconciliation)
        try:
            async with asyncio.timeout(timeout_s):
                return await coro
        finally:
            self._reconciliations.discard(reconciliation)
            _RECONCILING.reset(token)

    def _refusal(self, kind: ChildKind, handled_before: int) -> ActionCancelled | None:
        """Why a call may not start. A kill outranks shutdown: its run must not resume."""
        if self._closed_generation is not None:
            return ActionCancelled(kind, self._closed_generation)
        # A kill handled during the state read counts even if the gate has since reopened.
        if self._generation != handled_before:
            return ActionCancelled(kind, self._generation)
        if self._shutting_down:
            return ShutdownCancelled(kind, self._generation)
        return None

    async def _join(self, child: _Child, task: asyncio.Task[T]) -> T:
        caller = asyncio.current_task()
        assert caller is not None  # a coroutine always runs inside a task
        requests_before = caller.cancelling()
        try:
            result = await task
        except (asyncio.CancelledError, Exception) as err:
            if child.cancelled_as and caller.cancelling() == requests_before:
                raise child.cancelled_as from err
            raise
        finally:
            # Before the caller's clean-up runs, so no later cancel can interrupt it.
            del self._children[child]
        if child.cancelled_as:  # the child swallowed the cancellation
            raise child.cancelled_as
        return result

    def cancel_all(self, generation: int) -> int:
        """Close admission and cancel every child, once per kill-switch generation."""
        if generation <= self._generation:
            return 0
        self._generation = self._closed_generation = generation
        return self._cancel(ActionCancelled)

    def reopen(self) -> None:
        """Admit calls again after a release. Shutdown is never undone."""
        self._closed_generation = None

    def cancel_all_for_shutdown(self) -> int:
        self._shutting_down = True
        return self._cancel(ShutdownCancelled)

    def pending(self) -> list[PendingCall]:
        return [PendingCall(kind=child.kind, label=child.label) for child in self._children]

    def _cancel(self, error: type[ActionCancelled]) -> int:
        count = 0
        for child, task in self._children.items():
            # Never twice: a second cancel would interrupt the child's own clean-up.
            # `cancel()` is False for a finished child, which is not reported cancelled.
            if child.cancelled_as is None and task.cancel():
                child.cancelled_as = error(child.kind, self._generation)
                count += 1
        return count
