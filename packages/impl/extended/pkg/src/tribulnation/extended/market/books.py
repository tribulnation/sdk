"""Order books: REST snapshots and one shared WS book per market and depth.

An RFQ market's book is the venue's indicative one, derived from the market makers'
quotes. The `orderbooks/rfq` stream holds the orders waiting for a maker instead, never
the makers' prices, so it is not used (ADR 0084).
"""

from contextlib import asynccontextmanager

from typing_extensions import AsyncIterator, Literal, Sequence
from typed_extended.info.schemas import OrderbookLevel
from typed_extended.streams.schemas import OrderbookMessage, StreamOrderbookLevel
from tribulnation.sdk.core import (
  ApiError,
  MissingData,
  NetworkError,
  OverflowPolicy,
  Subscription,
  exception_wrapper,
)
from tribulnation.sdk.market import Book, detached_books

from ..core import Shared


def book_entries(rows: Sequence[OrderbookLevel]) -> list[Book.Entry]:
  """Book entries from REST price levels."""
  return [Book.Entry(r['price'], r['qty']) for r in rows]


def snapshot_entries(rows: Sequence[StreamOrderbookLevel]) -> list[Book.Entry]:
  """Book entries from a stream snapshot, whose `q` is the absolute size; a zero one is no
  level."""
  return [Book.Entry(r['p'], r['q']) for r in rows if r['q'] > 0]


def delta_entries(rows: Sequence[StreamOrderbookLevel]) -> list[Book.Entry]:
  """Book entries from a delta, at their absolute size `c` (`0` deletes the level).

  Raises:
    ApiError: A delta level carries no absolute size.
  """
  entries: list[Book.Entry] = []
  for r in rows:
    size = r.get('c')
    if size is None:
      raise ApiError(f'Extended book delta without its absolute size: {r}')
    entries.append(Book.Entry(r['p'], size))
  return entries


def frame_book(frame: OrderbookMessage) -> Book:
  """A snapshot frame as a full book, or a delta frame as the levels it changes."""
  data = frame['data']
  if frame['type'] == 'SNAPSHOT':
    return Book(
      bids=snapshot_entries(data['b']),
      asks=snapshot_entries(data['a']),
      time=frame['ts'],
    )
  return Book(
    bids=delta_entries(data['b']), asks=delta_entries(data['a']), time=frame['ts']
  )


async def depth(shared: Shared, market: str, *, levels: int | None = None) -> Book:
  """The whole aggregated REST book, with no timestamp; indicative on an RFQ market.

  Args:
    shared: The owner of the client.
    market: The market name.
    levels: Keep at most this many levels per side.

  Raises:
    MissingData: The venue has no book for the market (inactive or unknown).
  """
  raw = await shared.call(lambda: shared.client.info.orderbook(market))
  if raw is None:
    raise MissingData(
      f'Extended has no order book for {market} (inactive or unknown market)',
      market_id=market,
      field='depth',
    )
  book = Book(bids=book_entries(raw['bid']), asks=book_entries(raw['ask']))
  return book if levels is None else book.limit(levels)


def subscription(
  shared: Shared, market: str, *, depth: Literal['1'] | None
) -> Subscription[Book]:
  """One upstream book per market and depth, maintained from snapshots and deltas. Each
  opens a connection of its own."""
  key = market, depth
  if key not in shared.books:

    @exception_wrapper()
    async def connect() -> Subscription.Context[Book]:
      """Subscribe; the venue sends a snapshot, then deltas and a fresh snapshot a minute,
      or at depth 1 only snapshots."""
      stream = await shared.client.streams.orderbooks(market, depth=depth)

      @exception_wrapper()
      async def books() -> AsyncIterator[Book]:
        """Apply each frame, failing on a `seq` gap (a missed update)."""
        book = Book()
        seq: int | None = None
        async for frame in stream:
          if seq is not None and frame['seq'] != seq + 1:
            raise NetworkError(
              f'Extended order book {market} skipped updates: {seq} -> {frame["seq"]}'
            )
          seq = frame['seq']
          if frame['type'] == 'SNAPSHOT':
            book = frame_book(frame)
          else:
            book.update(frame_book(frame))
          yield book.frozen()

      return Subscription.Context(books(), exception_wrapper()(stream.unsubscribe))

    shared.books[key] = Subscription(connect)
  return shared.books[key]


@asynccontextmanager
async def depth_stream(
  shared: Shared,
  market: str,
  *,
  levels: int | None = None,
  queue_size: int = 1,
  overflow: OverflowPolicy = 'latest',
):
  """Fan out the shared best bid/offer at `levels=1`, else the shared full book; each
  subscriber gets its own copy, trimmed to `levels`.

  Args:
    shared: The owner of the client and its fan-outs.
    market: The market name; an RFQ market's book is indicative.
    levels: Keep at most this many levels per side.
    queue_size: Books buffered for this subscriber.
    overflow: What to do when the buffer is full.
  """
  upstream = subscription(shared, market, depth='1' if levels == 1 else None)

  async with upstream.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield detached_books(stream, levels)
