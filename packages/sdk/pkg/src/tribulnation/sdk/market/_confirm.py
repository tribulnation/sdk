"""Polling for `place_order`'s ``confirm`` (ADR 0083). Private: venues call it, users don't."""

from typing_extensions import Awaitable, Callable
from datetime import timedelta
from decimal import Decimal
import asyncio
import logging

log = logging.getLogger(__name__)


async def wait_final(
  id: str,
  read: Callable[[], Awaitable[Decimal | None]],
  timeout: timedelta,
  *,
  first: timedelta = timedelta(milliseconds=50),
  cap: timedelta = timedelta(milliseconds=500),
) -> Decimal | None:
  """Poll `read` until the order is final; its total unsigned fill, or `None` if not final in `timeout`.

  `read` is one read of the placed order `id`: its total unsigned fill once final, else
  `None`. The first read is after `first`, the wait doubling up to `cap`. A failed
  read is retried until the deadline, and only the last failure is logged; nothing
  raises, so the caller keeps its placement response. Each read gets at least `cap`,
  so the last may end that much past the deadline.
  """
  loop = asyncio.get_running_loop()
  deadline = loop.time() + timeout.total_seconds()
  delay = first.total_seconds()
  limit = cap.total_seconds()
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
