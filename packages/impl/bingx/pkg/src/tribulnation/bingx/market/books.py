"""Order books: REST snapshots and one shared WebSocket book per market and depth."""

from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal

from typing_extensions import Any, Callable, Literal, Sequence, TypeVar, get_args
from typed_bingx.spot.market.depth import SpotBook
from typed_bingx.spot.streams.public.depth import DepthMessage, SpotBookSnapshot
from typed_bingx.swap.market.depth import SwapBook
from typed_bingx.swap.streams.public.book_ticker import BookTickerMessage
from typed_bingx.swap.streams.public.depth import DepthMessage as SwapDepthMessage
from typed_bingx.swap.streams.public.depth import SwapBookSnapshot
from typed_core.util import StreamManager
from tribulnation.sdk.core import OverflowPolicy
from tribulnation.sdk.market import Book, detached_books

from ..core import BookFeed, BookLevels, ExchangeId, Shared, upstream

T = TypeVar('T', bound=int)

LEVELS: Sequence[BookLevels] = get_args(BookLevels)
"""The depths BingX serves a book at, smallest first. A spot REST book can have any."""
MAX_LEVELS = 1000
"""Most levels a side BingX serves; it refuses a larger request."""
PerpStreamLevels = Literal[5, 10, 20, 50, 100]
PERP_STREAM_LEVELS: Sequence[PerpStreamLevels] = get_args(PerpStreamLevels)
"""The depths BingX streams a perpetual's book at, smallest first."""
FAST_PERPS = ('BTC-USDT', 'ETH-USDT')
"""The perpetuals whose book BingX sends every 200 ms, not every 500."""


def parse_book(
  row: SpotBook | SpotBookSnapshot | SwapBook | SwapBookSnapshot, *, time: datetime
) -> Book:
  """A whole book: the REST read and every stream message are full snapshots."""
  return Book(
    bids=[Book.Entry(price, qty) for price, qty in row['bids']],
    asks=[Book.Entry(price, qty) for price, qty in row['asks']],
    time=time,
  )


def parse_message(message: DepthMessage) -> Book:
  """The book of one stream message."""
  return parse_book(message['data'], time=message['timestamp'])


def parse_perp_message(message: SwapDepthMessage) -> Book:
  """The book of one stream message of a perpetual."""
  return parse_book(message['data'], time=message['ts'])


def ticker_side(price: Decimal, qty: Decimal) -> list[Book.Entry]:
  """One side of a `bookTicker` message; empty when its price or size is zero."""
  return [Book.Entry(price, qty)] if price > 0 and qty > 0 else []


def parse_perp_ticker(message: BookTickerMessage) -> Book:
  """The best bid and ask of a perpetual, timed by the matching engine's `T`."""
  row = message['data']
  return Book(
    bids=ticker_side(row['b'], row['B']),
    asks=ticker_side(row['a'], row['A']),
    time=row['T'],
  )


def served_levels(levels: int | None, *, most: int = MAX_LEVELS) -> int:
  """The levels a side to serve: `most` when `levels` is `None` or more.

  Raises:
    ValueError: `levels` is below 1.
  """
  if levels is None:
    return most
  elif levels < 1:
    raise ValueError(f'levels must be at least 1, got {levels}')
  else:
    return min(levels, most)


def covering(depths: Sequence[T], levels: int) -> T:
  """The smallest of BingX's `depths` that has `levels` a side."""
  return next(depth for depth in depths if depth >= levels)


async def depth(shared: Shared, symbol: str, *, levels: int | None) -> Book:
  """The REST book, at most 1000 levels per side."""
  limit = served_levels(levels)
  row = await shared.call(lambda: shared.client.spot.market.depth(symbol, limit=limit))
  return parse_book(row, time=row['ts'])


async def perp_depth(shared: Shared, symbol: str, *, levels: int | None) -> Book:
  """The REST book of a perpetual, at most 1000 levels per side."""
  wanted = served_levels(levels)
  limit = covering(LEVELS, wanted)
  row = await shared.call(lambda: shared.client.swap.market.depth(symbol, limit=limit))
  return parse_book(row, time=row['T']).limit(wanted)


@asynccontextmanager
async def shared_stream(
  shared: Shared,
  key: tuple[ExchangeId, str, BookFeed],
  manager: Callable[[], StreamManager[Book, Any, Any]],
  *,
  levels: int,
  queue_size: int,
  overflow: OverflowPolicy,
):
  """Fan out the one book under `key`, opened with `manager`; each subscriber gets its own
  copy, trimmed to `levels`."""
  if key not in shared.books:
    shared.books[key] = upstream(manager)
  source = shared.books[key]
  async with source.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield detached_books(stream, levels)


def depth_stream(
  shared: Shared,
  symbol: str,
  *,
  levels: int | None,
  queue_size: int,
  overflow: OverflowPolicy,
):
  """The shared book of the smallest depth that covers `levels`."""
  wanted = served_levels(levels)
  level = covering(LEVELS, wanted)
  streams = shared.client.spot.streams.public
  return shared_stream(
    shared,
    ('spot', symbol, level),
    lambda: streams.depth(symbol, level=level).map(parse_message),
    levels=wanted,
    queue_size=queue_size,
    overflow=overflow,
  )


def perp_depth_stream(
  shared: Shared,
  symbol: str,
  *,
  levels: int | None,
  queue_size: int,
  overflow: OverflowPolicy,
):
  """The shared book of a perpetual: at `levels=1` its best bid/offer channel, else the
  smallest depth that covers `levels`. `FAST_PERPS` always read the depth, which BingX
  sends about twice as often as their best bid/offer, and so does demo trading, where
  the best bid/offer channel stays silent."""
  wanted = served_levels(levels, most=PERP_STREAM_LEVELS[-1])
  level = covering(PERP_STREAM_LEVELS, wanted)
  interval = '200ms' if symbol in FAST_PERPS else '500ms'
  streams = shared.client.swap.streams.public
  if wanted == 1 and symbol not in FAST_PERPS and not shared.demo:
    return shared_stream(
      shared,
      ('perp', symbol, 1),
      lambda: streams.book_ticker(symbol).map(parse_perp_ticker),
      levels=1,
      queue_size=queue_size,
      overflow=overflow,
    )
  else:
    return shared_stream(
      shared,
      ('perp', symbol, level),
      lambda: streams.depth(symbol, level=level, interval=interval).map(
        parse_perp_message
      ),
      levels=wanted,
      queue_size=queue_size,
      overflow=overflow,
    )
