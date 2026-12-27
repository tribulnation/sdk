"""Order books: REST snapshots and one shared WebSocket book per market."""

from contextlib import asynccontextmanager

from typing_extensions import Sequence
from typed_pacifica.markets.orderbook import Book as BookRow
from typed_pacifica.schemas import BookLevel
from typed_pacifica.streams.orderbook import BookUpdate
from tribulnation.sdk.core import OverflowPolicy, Subscription
from tribulnation.sdk.market import Book, detached_books

from ..core import Shared, upstream


def parse_book(row: BookRow | BookUpdate) -> Book:
  """A whole book: both the REST read and every stream message are full snapshots."""

  def entries(levels: Sequence[BookLevel]) -> list[Book.Entry]:
    """One side, best first."""
    return [Book.Entry(level['p'], level['a']) for level in levels]

  bids, asks = row['l']
  return Book(bids=entries(bids), asks=entries(asks), time=row['t'])


async def depth(shared: Shared, symbol: str, *, levels: int | None) -> Book:
  """The REST book, at most 10 levels per side."""
  row = await shared.call(lambda: shared.client.markets.orderbook(symbol))
  book = parse_book(row)
  return book if levels is None else book.limit(levels)


def subscription(shared: Shared, symbol: str) -> Subscription[Book]:
  """The market's one upstream book."""
  if symbol not in shared.books:
    shared.books[symbol] = upstream(
      lambda: shared.client.streams.orderbook(symbol, agg_level=1).map(parse_book)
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
