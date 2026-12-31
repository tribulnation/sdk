"""Native base-unit spot and linear perpetual books with shared snapshot feeds."""

from contextlib import asynccontextmanager
from decimal import Decimal
from typing_extensions import AsyncIterator, Literal
from typed_deribit.core import timestamp_millis
from typed_deribit.streams.market_data.book_grouped import GroupedBookUpdate
from typed_deribit.streams.market_data.quote import QuoteUpdate
from tribulnation.sdk.core import OverflowPolicy, Subscription, exception_wrapper
from tribulnation.sdk.market import Book, detached_books
from tribulnation.sdk.util import epoch_time
from .common import Shared


def parse_book(
  bids: list[tuple[float, float]], asks: list[tuple[float, float]]
) -> Book:
  """Translate both sides without multiplying already-base quantities by contract size."""
  return Book(
    bids=[
      Book.Entry(Decimal(str(p)), Decimal(str(q)))
      for p, q in sorted(bids, reverse=True)
    ],
    asks=[Book.Entry(Decimal(str(p)), Decimal(str(q))) for p, q in sorted(asks)],
  )


def parse_push(row: GroupedBookUpdate) -> Book:
  """A twenty-level push, timed by its last change."""
  book = parse_book(row['bids'], row['asks'])
  if (time := row.get('timestamp')) is not None:
    book.time = epoch_time(time, timestamp_millis)
  return book


def parse_quote(row: QuoteUpdate) -> Book:
  """A `quote` push as a one-level book, timed by its last change.

  An empty side has no price or amount: null or 0.
  """
  bid, bid_qty = row['best_bid_price'], row['best_bid_amount']
  ask, ask_qty = row['best_ask_price'], row['best_ask_amount']
  book = parse_book(
    [(bid, bid_qty)] if bid and bid_qty else [],
    [(ask, ask_qty)] if ask and ask_qty else [],
  )
  book.time = epoch_time(row['timestamp'], timestamp_millis)
  return book


def check_levels(levels: int | None, *, maximum: int) -> int:
  """The levels per side to serve: `levels` capped at `maximum`, twenty by default.

  `levels` is an upper bound, so a request above the read's maximum is served at the
  maximum rather than refused; only a non-positive request is invalid.
  """
  size = 20 if levels is None else levels
  if isinstance(size, bool) or not isinstance(size, int) or size < 1:
    raise ValueError('Deribit depth levels must be a positive integer')
  return min(size, maximum)


async def depth(shared: Shared, symbol: str, *, levels: int | None = None) -> Book:
  """Request the smallest native depth covering `levels`, capped at one hundred."""
  size = check_levels(levels, maximum=100)
  choices: tuple[Literal[1, 5, 10, 20, 50, 100], ...] = (1, 5, 10, 20, 50, 100)
  native: Literal[1, 5, 10, 20, 50, 100] = next(n for n in choices if n >= size)
  row = await shared.call(
    lambda: shared.client.market_data.get_order_book(symbol, depth=native)
  )
  return parse_book(row['bids'], row['asks']).limit(size)


def subscription(shared: Shared, symbol: str, *, top: bool) -> Subscription[Book]:
  """One public source per instrument and feed: `quote` for the `top`, else 20 levels."""
  sources = shared.quotes if top else shared.books
  if symbol not in sources:

    @exception_wrapper()
    async def connect() -> Subscription.Context[Book]:
      """Translate acquisition, iteration and unsubscribe errors at their boundaries."""
      feeds = shared.client.streams.market_data
      if top:
        stream = await feeds.quote(symbol).map(parse_quote)
      else:
        stream = await feeds.book_grouped(
          symbol, group='none', depth='20', interval='100ms'
        ).map(parse_push)

      @exception_wrapper()
      async def updates() -> AsyncIterator[Book]:
        """Each notification replaces the full book, rather than applying deltas."""
        async for book in stream:
          yield book

      return Subscription.Context(updates(), exception_wrapper()(stream.unsubscribe))

    sources[symbol] = Subscription(connect)
  return sources[symbol]


@asynccontextmanager
async def depth_stream(
  shared: Shared,
  symbol: str,
  *,
  levels: int | None = None,
  queue_size: int = 1,
  overflow: OverflowPolicy = 'latest',
):
  """Fan out fresh, independently trimmed books with bounded subscriber queues.

  `levels=1` reads the `quote` feed, any other `levels` the twenty-level one.
  """
  size = check_levels(levels, maximum=20)
  source = subscription(shared, symbol, top=size == 1)
  async with source.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield detached_books(stream, size)
