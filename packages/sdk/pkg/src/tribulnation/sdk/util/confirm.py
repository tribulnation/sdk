"""Polling for `place_order`'s ``confirm`` (ADR 0083), for venue implementations."""

from typing_extensions import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import asyncio
import logging

from tribulnation.sdk.market import Market, Order, OrderResponse

log = logging.getLogger(__name__)

FIRST_POLL = timedelta(milliseconds=100)
"""The wait before the first read."""
MAX_POLL = timedelta(seconds=1)
"""The longest wait between reads, and the least time a read gets."""


async def inactive_fill(market: Market, id: str) -> Decimal | None:
  """One read of order `id`: its unsigned fill once no longer active, else `None`."""
  if (state := await market.query_order(id)) is not None and not state.active:
    return abs(state.filled_qty)


async def wait_final(
  response: OrderResponse,
  read: Callable[[], Awaitable[Decimal | None]],
  timeout: timedelta | None,
) -> OrderResponse:
  """`response` with the order's total unsigned fill, polling `read` for up to `timeout`.

  `read` is one read of the placed order: its total unsigned fill once final, else
  `None`. `filled_qty` is `None` if the order is not final in time. The first read is
  after `FIRST_POLL`, the wait doubling up to `MAX_POLL`. A failed read is logged and
  retried until the deadline; nothing raises, so the caller keeps its placement
  response. Each read gets at least `MAX_POLL`, so the last may end that much past the
  deadline. With `timeout` `None`, `response` is returned unchanged, unread.
  """
  if timeout is None:
    return response
  else:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout.total_seconds()
    delay = FIRST_POLL.total_seconds()
    limit = MAX_POLL.total_seconds()
    while True:
      await asyncio.sleep(max(0.0, min(delay, deadline - loop.time())))
      try:
        fill = await asyncio.wait_for(read(), max(deadline - loop.time(), limit))
      except Exception:
        fill = None
        log.warning('Order %s: confirmation read failed', response.id, exc_info=True)
      if fill is not None or loop.time() >= deadline:
        return replace(response, filled_qty=fill)
      delay = min(delay * 2, limit)


async def confirm_each(
  orders: Sequence[Order],
  results: Sequence[OrderResponse | Exception],
  confirmed: Callable[[Order, OrderResponse], Awaitable[OrderResponse]],
) -> Sequence[OrderResponse | Exception]:
  """`confirmed` each placed order of a batch placement, concurrently; errors pass through."""

  async def one(
    order: Order, result: OrderResponse | Exception
  ) -> OrderResponse | Exception:
    if isinstance(result, Exception):
      return result
    else:
      return await confirmed(order, result)

  return await asyncio.gather(
    *[one(order, result) for order, result in zip(orders, results, strict=True)]
  )
