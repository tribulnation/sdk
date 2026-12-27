"""Order books: REST snapshots and one shared stream per market."""

from contextlib import asynccontextmanager

from typing_extensions import AsyncIterator, Sequence
from typed_bitstamp.market.order_book import MarketOrderBook
from typed_bitstamp.schemas import BookOrder, PriceLevel
from typed_bitstamp.streams.public.order_book import OrderBookSnapshot
from tribulnation.sdk.core import OverflowPolicy, Subscription
from tribulnation.sdk.market import Book, detached_books

from ..core import Shared, wrap_exceptions


def entries(rows: Sequence[PriceLevel | BookOrder]) -> list[Book.Entry]:
  """Book entries from rows that start with a price and a base amount."""
  return [Book.Entry(row[0], row[1]) for row in rows]


def parse_book(raw: MarketOrderBook | OrderBookSnapshot) -> Book:
  """A snapshot, timed to the microsecond by Bitstamp. A side without orders may be
  missing."""
  return Book(
    bids=entries(raw.get('bids', [])),
    asks=entries(raw.get('asks', [])),
    time=raw['microtimestamp'],
  )


def check_levels(levels: int | None):
  """Refuse a `levels` that would keep nothing."""
  if levels is not None and levels < 1:
    raise ValueError(f'levels must be at least 1, got {levels}')


async def depth(shared: Shared, name: str, *, levels: int | None = None) -> Book:
  """The whole aggregated book, or its best `levels` per side."""
  check_levels(levels)
  symbol = (await shared.row(name))['market_symbol']
  raw = await shared.call(lambda: shared.client.market.order_book(symbol, group=1))
  book = parse_book(raw)
  return book if levels is None else book.limit(levels)


def subscription(shared: Shared, name: str) -> Subscription[Book]:
  """One upstream per market. Every message is a whole snapshot of up to 100 levels per
  side, so there is no state to maintain."""
  if name not in shared.books:

    @wrap_exceptions
    async def connect() -> Subscription.Context[Book]:
      """Subscribe to the market's channel."""
      symbol = (await shared.row(name))['market_symbol']
      stream = await shared.client.streams.public.order_book(symbol)

      @wrap_exceptions
      async def books() -> AsyncIterator[Book]:
        """The book of each message."""
        async for message in stream:
          yield parse_book(message['data'])

      return Subscription.Context(books(), wrap_exceptions(stream.unsubscribe))

    shared.books[name] = Subscription(connect)
  return shared.books[name]


@asynccontextmanager
async def depth_stream(
  shared: Shared,
  name: str,
  *,
  levels: int | None = None,
  queue_size: int = 1,
  overflow: OverflowPolicy = 'latest',
):
  """Fan out the shared book; each subscriber gets its own copy, trimmed to `levels`.

  Args:
    shared: The owner of the client and its fan-outs.
    name: The market name.
    levels: Keep at most this many levels per side.
    queue_size: Books buffered for this subscriber.
    overflow: What to do when the buffer is full.
  """
  check_levels(levels)
  upstream = subscription(shared, name)
  async with upstream.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield detached_books(stream, levels)
