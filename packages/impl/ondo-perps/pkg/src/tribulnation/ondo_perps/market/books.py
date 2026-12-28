"""Order books: REST snapshots and one shared WebSocket book per market."""

from contextlib import asynccontextmanager

from typing_extensions import AsyncIterable, AsyncIterator
from typed_ondo_perps.schemas import OrderBook
from typed_ondo_perps.streams.public.depth_book import DepthBookUpdate
from tribulnation.sdk.core import OverflowPolicy, Subscription
from tribulnation.sdk.market import Book, detached_books

from ..core import Shared, wrap_exceptions

LEVELS = 100
"""The most levels per side the REST book serves; the stream is opened with as many."""


def parse_book(row: OrderBook) -> Book:
  """A whole book: both the REST read and every stream message are full snapshots."""
  return Book(
    bids=[Book.Entry(price, size) for price, size in row['bids']],
    asks=[Book.Entry(price, size) for price, size in row['asks']],
    time=row['time'],
  )


async def depth(shared: Shared, market: str, *, levels: int | None) -> Book:
  """The REST book, at most 100 levels per side."""
  book = parse_book(
    await shared.call(lambda: shared.client.market_data.depth(market, depth=LEVELS))
  )
  return book if levels is None else book.limit(levels)


def subscription(shared: Shared, market: str) -> Subscription[Book]:
  """The market's one upstream book."""

  async def books(stream: AsyncIterable[DepthBookUpdate]) -> AsyncIterator[Book]:
    """The book of every message; one sent before the market has a book has none."""
    async for update in stream:
      for row in update['data']:
        yield parse_book(row)

  @wrap_exceptions
  async def connect() -> Subscription.Context[Book]:
    """Subscribe on the client's one WebSocket connection."""
    public = shared.client.streams.public
    stream = await public.depth_book([market], limit=LEVELS)
    return Subscription.Context(
      wrap_exceptions(books)(stream), wrap_exceptions(stream.unsubscribe)
    )

  if market not in shared.books:
    shared.books[market] = Subscription(connect)
  return shared.books[market]


@asynccontextmanager
async def depth_stream(
  shared: Shared,
  market: str,
  *,
  levels: int | None,
  queue_size: int,
  overflow: OverflowPolicy,
):
  """Fan out the shared book; each subscriber gets its own copy, trimmed to `levels`."""
  source = subscription(shared, market)
  async with source.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield detached_books(stream, levels)
