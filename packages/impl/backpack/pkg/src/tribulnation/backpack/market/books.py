"""Order books: REST snapshots and one shared WebSocket book per market."""

from contextlib import asynccontextmanager
from datetime import datetime

from typing_extensions import AsyncIterator, Literal, Sequence
from typed_backpack.schemas import BookLevel
from tribulnation.sdk.core import NetworkError, OverflowPolicy, Subscription
from tribulnation.sdk.market import Book, detached_books

from ..core import Shared, wrap_exceptions

Limit = Literal['5', '10', '20', '50', '100', '500', '1000']
LIMITS: tuple[Limit, ...] = ('5', '10', '20', '50', '100', '500', '1000')
"""Levels per side a REST book can be limited to."""


def parse_book(
  *, bids: Sequence[BookLevel], asks: Sequence[BookLevel], time: datetime
) -> Book:
  """A whole book, or the levels of one that changed."""
  return Book(
    bids=[Book.Entry(*level) for level in bids],
    asks=[Book.Entry(*level) for level in asks],
    time=time,
  )


async def depth(shared: Shared, symbol: str, *, levels: int | None) -> Book:
  """The REST book, up to 5000 levels per side when `levels` is `None` or above 1000."""
  covering: list[Limit] = [x for x in LIMITS if levels is not None and int(x) >= levels]
  limit = covering[0] if covering else None
  row = await shared.call(lambda: shared.client.markets.depth(symbol, limit=limit))
  book = parse_book(bids=row['bids'], asks=row['asks'], time=row['timestamp'])
  return book if levels is None else book.limit(levels)


def subscription(shared: Shared, symbol: str) -> Subscription[Book]:
  """The market's one upstream book: a REST snapshot, then every change to it."""

  @wrap_exceptions
  async def connect() -> Subscription.Context[Book]:
    """Subscribe before reading the snapshot, so that no change falls between them."""
    stream = await shared.client.streams.public.depth(symbol)
    try:
      snapshot = await shared.call(lambda: shared.client.markets.depth(symbol))
    except BaseException:
      await stream.unsubscribe()
      raise

    @wrap_exceptions
    async def books() -> AsyncIterator[Book]:
      """The snapshot, then the book after each change it does not hold yet.

      Raises:
        NetworkError: A change is missing.
      """
      last = int(snapshot['lastUpdateId'])
      book = parse_book(
        bids=snapshot['bids'], asks=snapshot['asks'], time=snapshot['timestamp']
      )
      yield book.frozen()
      async for row in stream:
        if row['U'] > last + 1:
          raise NetworkError(
            f'Backpack book of {symbol} out of sequence: {row["U"]} follows {last}'
          )
        elif row['u'] > last:
          book.update(parse_book(bids=row['b'], asks=row['a'], time=row['T']))
          last = row['u']
          yield book.frozen()

    return Subscription.Context(books(), wrap_exceptions(stream.unsubscribe))

  if symbol not in shared.books:
    shared.books[symbol] = Subscription(connect)
  return shared.books[symbol]


@asynccontextmanager
async def depth_stream(
  shared: Shared,
  symbol: str,
  *,
  levels: int | None,
  queue_size: int,
  overflow: OverflowPolicy,
):
  """Fan out the shared book; each subscriber gets its own copy, trimmed to `levels`."""
  source = subscription(shared, symbol)
  async with source.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield detached_books(stream, levels)
