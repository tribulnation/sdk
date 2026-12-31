"""Order book, snapshot and stream."""

from typing_extensions import TYPE_CHECKING, AsyncIterable, AsyncIterator, Literal
from contextlib import asynccontextmanager
from decimal import Decimal

from tribulnation.sdk.core import OverflowPolicy
from tribulnation.sdk.market import Book, detached_books

from typed_kraken.spot.market_data.depth import OrderBook
from typed_kraken.streams.market_data.book import BookData, BookMessage
from typed_kraken.streams.market_data.ticker import TickerMessage

if TYPE_CHECKING:
  from .mixin import MarketMixin

BookDepth = Literal[10, 25, 100, 500, 1000]
"""The only per-side depths the `book` channel serves."""

BookFeed = BookDepth | Literal['bbo']
"""A depth of the `book` channel, or the best bid and offer of the `ticker` channel."""

BOOK_DEPTHS: tuple[BookDepth, ...] = (10, 25, 100, 500, 1000)

REST_DEPTH_MAX = 500
"""The most levels per side REST `Depth` serves; a larger `count` falls back to 100."""


def rest_count(levels: int | None) -> int | None:
  """The REST `count` for `levels`: capped at 500, since Kraken answers a larger count
  with its 100-level default rather than its deepest book (confirmed live)."""
  return levels if levels is None else min(levels, REST_DEPTH_MAX)


def book_depth(levels: int | None) -> BookDepth:
  """The smallest channel depth holding `levels` per side.

  The SDK asks for any number of levels; Kraken subscribes at one of five fixed
  depths. `None` takes the channel's own default of 10, and anything past 1000 is
  capped there, the deepest book the channel serves.

  Args:
    levels: Levels per side wanted, or `None` for the default.
  """
  if levels is None:
    return 10
  for depth in BOOK_DEPTHS:
    if levels <= depth:
      return depth
  return 1000


def parse_book(book: OrderBook) -> Book:
  """Map one REST `Depth` book onto a `Book`.

  Each level is `[price, volume, timestamp]`; the timestamp is dropped.
  """
  return Book(
    bids=[Book.Entry(price=p, qty=q) for p, q, _ in book.get('bids') or []],
    asks=[Book.Entry(price=p, qty=q) for p, q, _ in book.get('asks') or []],
  )


def parse_levels(data: BookData) -> Book:
  """Map one streamed push's levels onto a `Book`.

  The channel sends prices and quantities as JSON numbers, which the client keeps
  as `float`; each is transcribed through its shortest string representation.
  """
  return Book(
    bids=[
      Book.Entry(price=Decimal(str(e['price'])), qty=Decimal(str(e['qty'])))
      for e in data['bids']
    ],
    asks=[
      Book.Entry(price=Decimal(str(e['price'])), qty=Decimal(str(e['qty'])))
      for e in data['asks']
    ],
    time=data['timestamp'],
  )


def best(price: float, qty: float) -> list[Book.Entry]:
  """One side of a `ticker` push; empty when its price or quantity is zero."""
  entry = Book.Entry(price=Decimal(str(price)), qty=Decimal(str(qty)))
  return [entry] if entry.price > 0 and entry.qty > 0 else []


async def best_books(messages: AsyncIterable[TickerMessage]) -> AsyncIterator[Book]:
  """Map each `ticker` push, a whole best bid and offer, onto a one-level book."""
  async for message in messages:
    for data in message['data']:
      yield Book(
        bids=best(data['bid'], data['bid_qty']),
        asks=best(data['ask'], data['ask_qty']),
        time=data['timestamp'],
      )


async def fold_books(
  messages: AsyncIterable[BookMessage], depth: BookDepth
) -> AsyncIterator[Book]:
  """Fold the `book` channel's snapshot-then-updates pushes into whole books.

  The channel sends one full snapshot on subscribe and then only the changed
  levels, a zero quantity meaning the level was removed -- `Book.update`'s exact
  contract. A level that better ones push out of the subscribed depth is not removed:
  the client has to cut the book after each update. Each yielded book is `Book.frozen`,
  so a later push never mutates it; `depth_stream` gives each subscriber its own copy.

  Args:
    messages: The channel's pushes.
    depth: The subscribed depth.

  References:
    - [Book checksum guide](https://docs.kraken.com/api/docs/guides/spot-ws-book-v2/)
  """
  book = Book()
  async for message in messages:
    for data in message['data']:
      levels = parse_levels(data)
      if message['type'] == 'snapshot':
        book = levels
      else:
        book.update(levels)
        book = book.limit(depth)
      yield book.frozen()


async def depth(self: 'MarketMixin', *, levels: int | None = None) -> Book:
  """Fetch the market order book.

  `Depth` takes `count` as the maximum levels per side and answers keyed by the
  pair's internal name, whatever spelling was asked for. `count` is capped at 500
  (see `rest_count`).
  """
  raw = await self.call_kraken(
    lambda: self.client.spot.market_data.depth(self.altname, count=rest_count(levels))
  )
  return parse_book(raw[self.meta['pair']['key']])


@asynccontextmanager
async def depth_stream(
  self: 'MarketMixin',
  *,
  levels: int | None = None,
  queue_size: int = 1,
  overflow: OverflowPolicy = 'latest',
):
  """Subscribe to the market order book.

  `levels=1` reads the `ticker` channel, pushed on every change of the best bid or
  offer. Any other `levels` subscribes to `book` at the smallest of Kraken's fixed
  depths holding it (see `book_depth`), and each book is then trimmed to `levels` when
  one was given, so the SDK's arbitrary size is honoured exactly.
  """
  async with self.subscribe_depth(
    'bbo' if levels == 1 else book_depth(levels),
    queue_size=queue_size,
    overflow=overflow,
  ) as stream:
    yield detached_books(stream, levels)
