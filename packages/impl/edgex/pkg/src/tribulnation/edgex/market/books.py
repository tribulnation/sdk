"""Order books: REST snapshots and one shared stream per contract and level."""

from contextlib import asynccontextmanager

from typing_extensions import AsyncIterator
from typed_edgex.quote.depth import OrderBook
from typed_edgex.streams.depth import StreamDepth
from tribulnation.sdk.core import (
  MissingData,
  NetworkError,
  OverflowPolicy,
  Subscription,
  exception_wrapper,
)
from tribulnation.sdk.market import Book, detached_books

from ..core import BookLevel, Shared


def book_level(levels: int | None) -> BookLevel:
  """The smallest level covering `levels`, else 200, the most edgeX serves."""
  return 15 if levels is not None and levels <= 15 else 200


def parse_book(row: OrderBook | StreamDepth) -> Book:
  """A book, or the levels an update changes; a size of `0` removes its level."""
  return Book(
    bids=[Book.Entry(level['price'], level['size']) for level in row['bids']],
    asks=[Book.Entry(level['price'], level['size']) for level in row['asks']],
  )


async def depth(shared: Shared, market: str, *, levels: int | None) -> Book:
  """The REST book, with no timestamp.

  Raises:
    MissingData: edgeX has no book for the contract.
  """
  contract = await shared.contract(market)
  rows = await shared.call(
    lambda: shared.client.quote.depth(contract['contractId'], level=book_level(levels))
  )
  if not rows:
    raise MissingData(
      f'edgeX has no order book for {market}', market_id=market, field='depth'
    )
  book = parse_book(rows[0])
  return book if levels is None else book.limit(levels)


def subscription(
  shared: Shared, contract_id: str, level: BookLevel
) -> Subscription[Book]:
  """One upstream book per contract and level, maintained from its snapshot and updates."""
  key = (contract_id, level)
  if key not in shared.books:

    @exception_wrapper()
    async def connect() -> Subscription.Context[Book]:
      """Subscribe; edgeX sends a snapshot, then the levels that change."""
      stream = await shared.client.streams.depth(contract_id, level=level)

      @exception_wrapper()
      async def books() -> AsyncIterator[Book]:
        """Apply each message, failing on a version gap (a missed update)."""
        book = Book()
        version: int | None = None
        async for message in stream:
          for row in message['data']:
            if message['dataType'] == 'Snapshot':
              book = parse_book(row)
            elif row['startVersion'] == version:
              book.update(parse_book(row))
            else:
              raise NetworkError(
                f'edgeX order book {row["contractName"]} skipped updates: '
                f'{version} -> {row["startVersion"]}'
              )
            version = row['endVersion']
            yield book.frozen()

      return Subscription.Context(books(), exception_wrapper()(stream.unsubscribe))

    shared.books[key] = Subscription(connect)
  return shared.books[key]


@asynccontextmanager
async def depth_stream(
  shared: Shared,
  market: str,
  *,
  levels: int | None,
  queue_size: int,
  overflow: OverflowPolicy,
):
  """Fan out the shared book; each subscriber gets its own copy, trimmed to `levels`."""
  contract = await shared.contract(market)
  upstream = subscription(shared, contract['contractId'], book_level(levels))
  async with upstream.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield detached_books(stream, levels)
