"""In-flight registry. WP-01 stub (awaits directly, cancels nothing); owner WP-09."""

from collections.abc import Coroutine
from typing import Any, Literal, TypeVar

T = TypeVar("T")
ChildKind = Literal["forge_write", "model", "git"]


class InFlightRegistry:
    async def run(self, kind: ChildKind, coro: Coroutine[Any, Any, T], *, label: str = "") -> T:
        return await coro

    def cancel_all(self, generation: int) -> int:
        return 0

    def cancel_all_for_shutdown(self) -> int:
        return 0
