"""In-flight child-task registry (COMPONENT_DESIGN C10, ADR-019).

Only the child tasks created here are ever cancelled; the awaiting caller never is.
"""

import asyncio
import contextvars
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from contextproof_agent.domain.errors import ActionCancelled, ShutdownCancelled
from contextproof_agent.domain.models import FrozenModel

T = TypeVar("T")
ChildKind = Literal["forge_write", "model", "git"]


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


class InFlightRegistry:
    def __init__(self) -> None:
        self._children: dict[_Child, asyncio.Task[Any]] = {}
        self._generation = 0

    async def run(self, kind: ChildKind, coro: Coroutine[Any, Any, T], *, label: str = "") -> T:
        """Await `coro` as a cancellable child task (directly if already inside one)."""
        # A task that outlived its child inherits the variable but is no longer covered.
        if _ENCLOSING.get() in self._children:
            return await coro
        child = _Child(kind, label)
        context = contextvars.copy_context()
        context.run(_ENCLOSING.set, child)
        task = asyncio.create_task(coro, context=context)
        self._children[child] = task
        return await self._join(child, task)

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
        """Cancel every child for a kill-switch generation, once per generation."""
        if generation <= self._generation:
            return 0
        self._generation = generation
        return self._cancel(ActionCancelled)

    def cancel_all_for_shutdown(self) -> int:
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
