"""Order books: REST snapshots and one shared WebSocket book per market."""

from contextlib import asynccontextmanager

from typing_extensions import AsyncIterable, AsyncIterator
from typed_ondo_perps.schemas import OrderBook, SpotOrderBook
from typed_ondo_perps.streams.public.depth_book import DepthBookUpdate
from typed_ondo_perps.streams.spot_public.depth_book import SpotDepthBookUpdate
from tribulnation.sdk.core import OverflowPolicy, Subscription
from tribulnation.sdk.market import Book, detached_books

from ..core import Kind, Shared, wrap_exceptions

LEVELS = 100
"""The most levels per side the REST book serves; the stream is opened with as many."""


def parse_book(row: OrderBook | SpotOrderBook) -> Book:
  """A whole book: both the REST read and every stream message are full snapshots."""
  return Book(
    bids=[Book.Entry(price, size) for price, size in row['bids'] or []],
    asks=[Book.Entry(price, size) for price, size in row['asks'] or []],
    time=row['time'],
  )


async def depth(shared: Shared, market: str, kind: Kind, *, levels: int | None) -> Book:
  """The REST book, at most 100 levels per side."""
  api = shared.client.market_data if kind == 'perp' else shared.client.spot.market_data
  book = parse_book(await shared.call(lambda: api.depth(market, depth=LEVELS)))
  return book if levels is None else book.limit(levels)


def subscription(shared: Shared, market: str, kind: Kind) -> Subscription[Book]:
  """The market's one upstream book."""

  async def books(
    stream: AsyncIterable[DepthBookUpdate | SpotDepthBookUpdate],
  ) -> AsyncIterator[Book]:
    """The book of every message; one sent before the market has a book has none."""
    async for update in stream:
      for row in update['data']:
        yield parse_book(row)

  streams = shared.client.streams
  api = streams.public if kind == 'perp' else streams.spot_public

  @wrap_exceptions
  async def connect() -> Subscription.Context[Book]:
    """Subscribe on the client's one WebSocket connection."""
    stream = await api.depth_book([market], limit=LEVELS)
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
  kind: Kind,
  *,
  levels: int | None,
  queue_size: int,
  overflow: OverflowPolicy,
):
  """Fan out the shared book; each subscriber gets its own copy, trimmed to `levels`."""
  source = subscription(shared, market, kind)
  async with source.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield detached_books(stream, levels)
