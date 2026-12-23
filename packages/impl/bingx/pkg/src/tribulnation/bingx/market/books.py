"""Order books: REST snapshots and one shared WebSocket book per market and depth."""

from contextlib import asynccontextmanager
from datetime import datetime

from typing_extensions import Sequence, get_args
from typed_bingx.spot.market.depth import SpotBook
from typed_bingx.spot.streams.public.depth import DepthMessage, SpotBookSnapshot
from tribulnation.sdk.core import OverflowPolicy
from tribulnation.sdk.market import Book, detached_books

from ..core import BookLevels, Shared, upstream

STREAM_LEVELS: Sequence[BookLevels] = get_args(BookLevels)
"""The depths BingX streams a book at, smallest first."""
MAX_LEVELS = 1000
"""Most levels a side BingX serves; it refuses a larger request."""


def parse_book(row: SpotBook | SpotBookSnapshot, *, time: datetime) -> Book:
  """A whole book: the REST read and every stream message are full snapshots."""
  return Book(
    bids=[Book.Entry(price, qty) for price, qty in row['bids']],
    asks=[Book.Entry(price, qty) for price, qty in row['asks']],
    time=time,
  )


def parse_message(message: DepthMessage) -> Book:
  """The book of one stream message."""
  return parse_book(message['data'], time=message['timestamp'])


def served_levels(levels: int | None) -> int:
  """The levels a side to serve: all BingX has when `levels` is `None` or more.

  Raises:
    ValueError: `levels` is below 1.
  """
  if levels is None:
    return MAX_LEVELS
  elif levels < 1:
    raise ValueError(f'levels must be at least 1, got {levels}')
  else:
    return min(levels, MAX_LEVELS)


async def depth(shared: Shared, symbol: str, *, levels: int | None) -> Book:
  """The REST book, at most 1000 levels per side."""
  limit = served_levels(levels)
  row = await shared.call(lambda: shared.client.spot.market.depth(symbol, limit=limit))
  return parse_book(row, time=row['ts'])


@asynccontextmanager
async def depth_stream(
  shared: Shared,
  symbol: str,
  *,
  levels: int | None,
  queue_size: int,
  overflow: OverflowPolicy,
):
  """Fan out the shared book of the smallest depth that covers `levels`; each subscriber
  gets its own copy, trimmed to them."""
  wanted = served_levels(levels)
  level: BookLevels = next(depth for depth in STREAM_LEVELS if depth >= wanted)
  if (symbol, level) not in shared.books:
    shared.books[symbol, level] = upstream(
      lambda: shared.client.spot.streams.public.depth(symbol, level=level).map(
        parse_message
      )
    )
  source = shared.books[symbol, level]
  async with source.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield detached_books(stream, wanted)
