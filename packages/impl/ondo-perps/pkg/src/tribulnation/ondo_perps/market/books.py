"""Order books: REST snapshots, and one shared WebSocket book and best bid and offer per
market."""

from contextlib import asynccontextmanager

from typing_extensions import AsyncIterable, AsyncIterator
from typed_ondo_perps.schemas import OrderBook
from typed_ondo_perps.streams.public.depth_book import DepthBookUpdate
from typed_ondo_perps.streams.public.top_of_book import TopOfBookUpdate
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


def subscription(shared: Shared, market: str, *, top: bool) -> Subscription[Book]:
  """The market's one upstream per channel: its best bid and offer (`top`), or its book."""
  sources = shared.quotes if top else shared.books

  async def books(
    stream: AsyncIterable[DepthBookUpdate | TopOfBookUpdate],
  ) -> AsyncIterator[Book]:
    """The book of every message; one sent before the market has a book has none."""
    async for update in stream:
      for row in update['data']:
        yield parse_book(row)

  @wrap_exceptions
  async def connect() -> Subscription.Context[Book]:
    """Subscribe on the client's one WebSocket connection."""
    public = shared.client.streams.public
    if top:
      stream = await public.top_of_book([market])
    else:
      stream = await public.depth_book([market], limit=LEVELS)
    return Subscription.Context(
      wrap_exceptions(books)(stream), wrap_exceptions(stream.unsubscribe)
    )

  if market not in sources:
    sources[market] = Subscription(connect)
  return sources[market]


@asynccontextmanager
async def depth_stream(
  shared: Shared,
  market: str,
  *,
  levels: int | None,
  queue_size: int,
  overflow: OverflowPolicy,
):
  """Fan out a shared book; each subscriber gets its own copy, trimmed to `levels`.

  `levels=1` reads the top-of-book channel, any other `levels` the book channel.
  """
  source = subscription(shared, market, top=levels == 1)
  async with source.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield detached_books(stream, levels)
