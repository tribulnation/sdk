"""Public depth snapshots and shared WebSocket books of 50 levels or the best one."""

from contextlib import asynccontextmanager
from decimal import Decimal
from typing_extensions import AsyncIterable, AsyncIterator

from typed_kucoin.streams.futures_public.ticker_v2 import FuturesTickerV2Update
from typed_kucoin.streams.spot_margin_public.orderbook_level1 import (
  OrderbookLevel1Update,
)
from tribulnation.sdk.core import OverflowPolicy, Subscription, exception_wrapper
from tribulnation.sdk.market import Book, detached_books
from .common import Shared


def capped_levels(levels: int | None, *, maximum: int) -> int | None:
  """The levels per side to serve: `levels` capped at the read's `maximum`.

  `levels` is an upper bound, so a request above the qualified depth is served at
  that depth rather than refused; only a non-positive request is invalid.
  """
  if levels is not None and levels < 1:
    raise ValueError('KuCoin depth levels must be positive')
  return levels if levels is None else min(levels, maximum)


async def depth(
  shared: Shared,
  exchange: str,
  symbol: str,
  multiplier: Decimal,
  *,
  levels: int | None = None,
) -> Book:
  """Read public partial books; linear perpetual sizes are contract lots."""
  levels = capped_levels(levels, maximum=100)
  size = '100' if levels is not None and levels > 20 else '20'
  if exchange == 'spot':
    raw = await shared.call(
      lambda: shared.client.spot.part_orderbook(size, symbol=symbol)
    )
    book = Book(
      bids=[Book.Entry(p, q) for p, q in raw['bids']],
      asks=[Book.Entry(p, q) for p, q in raw['asks']],
    )
  else:
    raw_perp = await shared.call(
      lambda: shared.client.futures.part_orderbook(size, symbol=symbol)
    )
    book = Book(
      bids=[
        Book.Entry(Decimal(str(p)), Decimal(q) * multiplier)
        for p, q in raw_perp['bids']
      ],
      asks=[
        Book.Entry(Decimal(str(p)), Decimal(q) * multiplier)
        for p, q in raw_perp['asks']
      ],
    )
  return book if levels is None else book.limit(levels)


def subscription(
  shared: Shared, exchange: str, symbol: str, multiplier: Decimal
) -> Subscription[Book]:
  """Reuse one 50-level upstream per exchange and symbol."""
  key = (exchange, symbol)
  if key not in shared.books:

    @exception_wrapper()
    async def connect() -> Subscription.Context[Book]:
      """Translate stream acquisition, iteration and unsubscribe failures."""
      if exchange == 'spot':
        stream = await shared.client.streams.spot_margin_public.orderbook_level50(
          symbol
        )

        @exception_wrapper()
        async def spot_books() -> AsyncIterator[Book]:
          """Each push replaces the complete 50-level snapshot."""
          async for row in stream:
            yield Book(
              bids=[Book.Entry(p, q) for p, q in row['bids']],
              asks=[Book.Entry(p, q) for p, q in row['asks']],
              time=row['timestamp'],
            )

        return Subscription.Context(
          spot_books(), exception_wrapper()(stream.unsubscribe)
        )
      stream_perp = await shared.client.streams.futures_public.orderbook_level50(symbol)

      @exception_wrapper()
      async def perp_books() -> AsyncIterator[Book]:
        """Convert contract lots on both sides into base quantities."""
        async for row in stream_perp:
          yield Book(
            bids=[Book.Entry(p, Decimal(q) * multiplier) for p, q in row['bids']],
            asks=[Book.Entry(p, Decimal(q) * multiplier) for p, q in row['asks']],
            time=row['timestamp'],
          )

      return Subscription.Context(
        perp_books(), exception_wrapper()(stream_perp.unsubscribe)
      )

    shared.books[key] = Subscription(connect)
  return shared.books[key]


def best(price: Decimal, qty: Decimal) -> list[Book.Entry]:
  """One side of a best bid/offer push; empty when its price or size is zero."""
  return [Book.Entry(price, qty)] if price > 0 and qty > 0 else []


@exception_wrapper()
async def spot_quotes(
  rows: AsyncIterable[OrderbookLevel1Update],
) -> AsyncIterator[Book]:
  """Each push is the whole best bid and offer."""
  async for row in rows:
    yield Book(bids=best(*row['bids']), asks=best(*row['asks']), time=row['timestamp'])


@exception_wrapper()
async def perp_quotes(
  rows: AsyncIterable[FuturesTickerV2Update], multiplier: Decimal
) -> AsyncIterator[Book]:
  """Each push is the whole best bid and offer, its contract lots made base quantities."""
  async for row in rows:
    yield Book(
      bids=best(row['bestBidPrice'], row['bestBidSize'] * multiplier),
      asks=best(row['bestAskPrice'], row['bestAskSize'] * multiplier),
      time=row['ts'],
    )


def quote_subscription(
  shared: Shared, exchange: str, symbol: str, multiplier: Decimal
) -> Subscription[Book]:
  """Reuse one best bid/offer upstream per exchange and symbol."""
  key = (exchange, symbol)
  if key not in shared.quotes:

    @exception_wrapper()
    async def connect() -> Subscription.Context[Book]:
      """Open the exchange's best bid/offer feed."""
      if exchange == 'spot':
        stream = await shared.client.streams.spot_margin_public.orderbook_level1(symbol)
        books = spot_quotes(stream)
      else:
        stream = await shared.client.streams.futures_public.ticker_v2(symbol)
        books = perp_quotes(stream, multiplier)
      return Subscription.Context(books, exception_wrapper()(stream.unsubscribe))

    shared.quotes[key] = Subscription(connect)
  return shared.quotes[key]


@asynccontextmanager
async def depth_stream(
  shared: Shared,
  exchange: str,
  symbol: str,
  multiplier: Decimal,
  *,
  levels: int | None = None,
  queue_size: int = 1,
  overflow: OverflowPolicy = 'latest',
):
  """Fan out a snapshot feed with the SDK's bounded per-subscriber queues.

  `levels=1` reads the best bid/offer feed, any other `levels` the 50-level one.
  """
  levels = capped_levels(levels, maximum=50)
  open_feed = quote_subscription if levels == 1 else subscription
  source = open_feed(shared, exchange, symbol, multiplier)

  async with source.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield detached_books(stream, levels)
