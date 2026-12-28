"""The indicative order book: GMX's price impact, which it publishes as levels."""

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal

from typing_extensions import (
  AsyncIterable,
  AsyncIterator,
  Awaitable,
  Callable,
  Sequence,
)
from typed_core.util import Stream
from typed_gmx.core import NetworkError
from typed_gmx.streams.book import BookFrame
from tribulnation.sdk.core import NotSupported, OverflowPolicy, Subscription
from tribulnation.sdk.core.stream import SkippingView
from tribulnation.sdk.market import Book

from ..core import Shared, wrap_exceptions

log = logging.getLogger(__name__)

REOPEN_DELAY = 0.5
"""Seconds between the first two attempts to reopen a book; each wait doubles."""
MAX_REOPEN_DELAY = 8.0
GIVE_UP_AFTER = 60.0
"""Seconds a book may stay down before its subscribers get the error."""


def require_book(shared: Shared):
  """Check that GMX publishes books on the chain.

  Raises:
    NotSupported: It is the testnet.
  """
  if shared.venue_id == 'gmx_testnet':
    raise NotSupported('GMX publishes no order book on its testnet')


def book_of(
  *,
  asks: Sequence[tuple[Decimal, Decimal]],
  bids: Sequence[tuple[Decimal, Decimal]],
  time: datetime | None,
  levels: int | None,
) -> Book:
  """A book of the caller's own, cut to `levels`."""
  return Book(
    asks=[Book.Entry(price, qty) for price, qty in asks[:levels]],
    bids=[Book.Entry(price, qty) for price, qty in bids[:levels]],
    time=time,
  )


async def depth(shared: Shared, symbol: str, *, levels: int | None) -> Book:
  """The book now."""
  require_book(shared)
  address = (await shared.market(symbol)).address
  book = await shared.call(lambda: shared.client.api.markets.book(address))
  return book_of(
    asks=book['asks'], bids=book['bids'], time=book['originTs'], levels=levels
  )


def book_frames(shared: Shared, address: str) -> Subscription[BookFrame]:
  """A market's books, over the connections that GMX closes every 12 to 18 minutes.

  Every frame is a whole book, so a reopened one just goes on.
  """

  async def reopen() -> Stream[BookFrame, object, object]:
    """Subscribe again, waiting longer after each failure.

    Raises:
      NetworkError: It stayed down for `GIVE_UP_AFTER`, or the client was closed.
    """
    loop = asyncio.get_running_loop()
    end, delay = loop.time() + GIVE_UP_AFTER, REOPEN_DELAY
    while True:
      if shared.closed.is_set():
        raise NetworkError('The GMX client was closed')
      try:
        return await shared.client.streams.book(address)
      except NetworkError:
        if loop.time() + delay > end:
          raise
      await asyncio.sleep(delay)
      delay = min(2 * delay, MAX_REOPEN_DELAY)

  @wrap_exceptions
  async def connect() -> tuple[
    AsyncIterable[BookFrame], Callable[[], Awaitable[object]]
  ]:
    """Subscribe to the book."""
    stream: Stream[BookFrame, object, object]
    stream = await shared.client.streams.book(address)

    @wrap_exceptions
    async def frames() -> AsyncIterator[BookFrame]:
      """Its frames, across dropped connections."""
      nonlocal stream
      while True:
        try:
          async for frame in stream:
            yield frame
          break
        except NetworkError as error:
          log.info('GMX book %s dropped, reopening: %s', address, error)
        stream = await reopen()

    @wrap_exceptions
    async def unsubscribe():
      """Leave the subscription open now."""
      await stream.unsubscribe()

    return frames(), unsubscribe

  return Subscription[BookFrame].of(connect)


@asynccontextmanager
async def depth_stream(
  shared: Shared,
  symbol: str,
  *,
  levels: int | None,
  queue_size: int,
  overflow: OverflowPolicy,
):
  """The book, each time GMX sends it."""
  require_book(shared)
  address = (await shared.market(symbol)).address
  if address not in shared.books:
    shared.books[address] = book_frames(shared, address)
  async with shared.books[address].subscribe(
    queue_size=queue_size, overflow=overflow
  ) as frames:

    async def books() -> AsyncIterator[Book]:
      """The book of each frame."""
      async for frame in frames:
        yield book_of(
          asks=frame['data']['asks'],
          bids=frame['data']['bids'],
          time=frame.get('originTs'),
          levels=levels,
        )

    yield SkippingView(books(), frames)
