"""Polling for `place_order`'s ``confirm`` (ADR 0083). Private: venues call it, users don't."""

from typing_extensions import Awaitable, Callable
from datetime import timedelta
from decimal import Decimal
import asyncio
import logging

log = logging.getLogger(__name__)

FIRST_POLL = timedelta(milliseconds=100)
"""The wait before the first read."""
MAX_POLL = timedelta(seconds=1)
"""The longest wait between reads, and the least time a read gets."""


async def wait_final(
  id: str, read: Callable[[], Awaitable[Decimal | None]], timeout: timedelta
) -> Decimal | None:
  """Poll `read` until the order is final; its total unsigned fill, or `None` if not final in `timeout`.

  `read` is one read of the placed order `id`: its total unsigned fill once final, else
  `None`. The first read is after `FIRST_POLL`, the wait doubling up to `MAX_POLL`,
  for every venue. A failed read is retried until the deadline, and only the last
  failure is logged; nothing raises, so the caller keeps its placement response. Each
  read gets at least `MAX_POLL`, so the last may end that much past the deadline.
  """
  loop = asyncio.get_running_loop()
  deadline = loop.time() + timeout.total_seconds()
  delay = FIRST_POLL.total_seconds()
  limit = MAX_POLL.total_seconds()
  while True:
    await asyncio.sleep(max(0.0, min(delay, deadline - loop.time())))
    try:
      fill = await asyncio.wait_for(read(), max(deadline - loop.time(), limit))
    except Exception as e:
      fill = None
      if loop.time() >= deadline:
        log.warning('Order %s: confirmation read failed: %r', id, e)
    if fill is not None or loop.time() >= deadline:
      return fill
    delay = min(delay * 2, limit)
