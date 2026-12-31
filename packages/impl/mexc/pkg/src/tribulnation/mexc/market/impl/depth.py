from typing_extensions import AsyncIterable, AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
import asyncio
from contextlib import asynccontextmanager, suppress

from tribulnation.sdk.market import Book, detached_books
from tribulnation.sdk.core import NetworkError, OverflowPolicy
from tribulnation.mexc.core.exc import wrap_exceptions
from typed_mexc import MEXC
from typed_mexc.spot.http.market.depth import OrderBook
from typed_mexc.spot.streams.core.proto import (
  PublicAggreDepthsV3Api,
  PublicBookTickerBatchV3Api,
)

from .mixin import MarketMixin


@wrap_exceptions
async def depth(self: MarketMixin, *, levels: int | None = None) -> Book:
  r = await self.client.spot.http.market.depth(
    symbol=self.instrument, validate=self.shared.validate, limit=levels
  )
  return Book(
    asks=[Book.Entry(price=Decimal(p), qty=Decimal(q)) for p, q in r['asks']],
    bids=[Book.Entry(price=Decimal(p), qty=Decimal(q)) for p, q in r['bids']],
  )


@dataclass(kw_only=True)
class DepthUpdate:
  from_version: int
  to_version: int
  book: Book


def parse_snapshot(reply: OrderBook) -> tuple[int, Book]:
  return int(reply['lastUpdateId']), Book(
    asks=[Book.Entry(price=Decimal(p), qty=Decimal(q)) for p, q in reply['asks']],
    bids=[Book.Entry(price=Decimal(p), qty=Decimal(q)) for p, q in reply['bids']],
  )


def parse_update(msg: PublicAggreDepthsV3Api) -> DepthUpdate:
  return DepthUpdate(
    from_version=int(msg.from_version),
    to_version=int(msg.to_version),
    book=Book(
      asks=[
        Book.Entry(price=Decimal(a.price), qty=Decimal(a.quantity)) for a in msg.asks
      ],
      bids=[
        Book.Entry(price=Decimal(b.price), qty=Decimal(b.quantity)) for b in msg.bids
      ],
    ),
  )


def drain_updates(queue: asyncio.Queue[DepthUpdate], cache: list[DepthUpdate]) -> None:
  while not queue.empty():
    cache.append(queue.get_nowait())


async def receive_update(
  queue: asyncio.Queue[DepthUpdate],
  collector: asyncio.Task[None],
) -> DepthUpdate:
  """Read the next diff, releasing the child read if reconstruction is cancelled."""
  if not queue.empty():
    return queue.get_nowait()

  pending_update = asyncio.create_task(queue.get())
  try:
    done, _ = await asyncio.wait(
      {pending_update, collector},
      return_when=asyncio.FIRST_COMPLETED,
    )
    if pending_update in done:
      return pending_update.result()
  finally:
    pending_update.cancel()
    with suppress(asyncio.CancelledError):
      await pending_update
  exc = collector.exception()
  if exc is not None:
    raise exc
  raise RuntimeError('Depth update stream ended')


async def synchronized_book(
  client: MEXC,
  symbol: str,
  queue: asyncio.Queue[DepthUpdate],
  collector: asyncio.Task[None],
  levels: int | None = None,
) -> tuple[int, Book]:
  cache = [await receive_update(queue, collector)]

  while True:
    first = cache[0]
    version, book = parse_snapshot(
      await client.spot.http.market.depth(symbol=symbol, limit=levels)
    )
    drain_updates(queue, cache)

    if version < first.from_version:
      continue

    cache = [update for update in cache if update.to_version > version]
    if cache and cache[0].from_version > version + 1:
      cache = [await receive_update(queue, collector)]
      continue

    for update in cache:
      if update.to_version <= version:
        continue
      if update.from_version > version + 1:
        break
      book.update(update.book)
      version = update.to_version
    else:
      return version, book

    cache = [await receive_update(queue, collector)]


@wrap_exceptions
async def reconstruct_books(
  client: MEXC,
  symbol: str,
  updates: AsyncIterable[PublicAggreDepthsV3Api],
  *,
  levels: int | None = None,
) -> AsyncIterator[Book]:
  """Reconstruct a live order book from MEXC's snapshot + incremental diff feed.

  Runs once per shared subscription (not per consumer): the resulting full-book
  snapshots are fanned out by the `Subscription`, so each consumer's bounded
  inbox holds whole books rather than a growing backlog of raw diffs.
  """
  queue: asyncio.Queue[DepthUpdate] = asyncio.Queue(maxsize=100)

  async def collect() -> None:
    async for msg in updates:
      if queue.full():
        raise NetworkError('Depth reconstruction fell behind')
      queue.put_nowait(parse_update(msg))

  collector = asyncio.create_task(collect())
  try:
    while True:
      version, book = await synchronized_book(
        client, symbol, queue, collector, levels=levels
      )
      yield book.frozen()

      while True:
        update = await receive_update(queue, collector)
        if update.to_version <= version:
          continue
        if update.from_version != version + 1:
          break
        book.update(update.book)
        version = update.to_version
        yield book.frozen()
  finally:
    collector.cancel()
    with suppress(asyncio.CancelledError):
      await collector


def ticker_side(price: str, qty: str) -> list[Book.Entry]:
  """One side of a `bookTicker` quote; empty when its price or quantity is missing or
  zero."""
  entry = Book.Entry(Decimal(price or 0), Decimal(qty or 0))
  return [entry] if entry.price > 0 and entry.qty > 0 else []


@wrap_exceptions
async def ticker_books(
  batches: AsyncIterable[PublicBookTickerBatchV3Api],
) -> AsyncIterator[Book]:
  """Every quote of the `bookTicker` batches as a one-level book; none carries a time."""
  async for batch in batches:
    for quote in batch.items:
      yield Book(
        bids=ticker_side(quote.bid_price, quote.bid_quantity),
        asks=ticker_side(quote.ask_price, quote.ask_quantity),
      )


@asynccontextmanager
@wrap_exceptions
async def depth_stream(
  self: MarketMixin,
  *,
  levels: int | None = None,
  queue_size: int = 1,
  overflow: OverflowPolicy = 'latest',
):
  """Subscribe to a shared streaming book: MEXC's best bid/offer feed at `levels=1`, else
  the full book, of which `levels` trims each subscriber's copy."""
  subscribe = self.subscribe_ticker if levels == 1 else self.subscribe_depth
  async with subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield detached_books(stream, levels)
