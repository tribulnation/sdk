"""Order books: REST snapshots and one shared WebSocket book per market."""

from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal

from typing_extensions import Sequence
from typed_phoenix.streams.l2_book import L2Book
from tribulnation.sdk.core import OverflowPolicy, Subscription
from tribulnation.sdk.market import Book, detached_books

from ..core import Shared, upstream

Levels = Sequence[tuple[Decimal, Decimal]]
"""One side of a book, best first: prices and sizes."""


def parse_book(*, bids: Levels, asks: Levels, time: datetime | None) -> Book:
  """A whole book."""
  return Book(
    bids=[Book.Entry(price, qty) for price, qty in bids],
    asks=[Book.Entry(price, qty) for price, qty in asks],
    time=time,
  )


def parse_update(row: L2Book) -> Book:
  """A message of the stream: the whole book, with its time to the second."""
  return parse_book(bids=row['bids'], asks=row['asks'], time=row['timestamp'])


async def depth(shared: Shared, symbol: str, *, levels: int | None) -> Book:
  """The REST book. Phoenix does not say when it was taken."""
  row = await shared.call(lambda: shared.client.exchange.orderbook(symbol))
  book = parse_book(bids=row['bids'], asks=row['asks'], time=None)
  return book if levels is None else book.limit(levels)


def subscription(shared: Shared, symbol: str) -> Subscription[Book]:
  """The market's one upstream book."""
  if symbol not in shared.books:
    shared.books[symbol] = upstream(
      lambda: shared.client.streams.l2_book(symbol).map(parse_update)
    )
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
