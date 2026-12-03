from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aio_pika.abc import AbstractConnection, AbstractIncomingMessage


async def consume_deliveries(
    connection: AbstractConnection,
    queue_name: str,
    dispatch: Callable[[AbstractIncomingMessage], Awaitable[None]],
    *,
    prefetch_count: int = 10,
) -> None:
    raise NotImplementedError
