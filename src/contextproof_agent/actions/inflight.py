"""In-flight registry. WP-01 stub (awaits directly, cancels nothing); owner WP-09."""

from collections.abc import Awaitable
from typing import Literal, TypeVar

T = TypeVar("T")
ChildKind = Literal["forge_write", "model", "git"]


class InFlightRegistry:
    async def run(self, kind: ChildKind, coro: Awaitable[T], *, label: str = "") -> T:
        return await coro

    def cancel_all(self, generation: int) -> int:
        return 0
