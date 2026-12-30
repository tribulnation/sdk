"""Shared book and fill streams, including account listen-key renewal."""

import asyncio
from contextlib import AsyncExitStack, suppress
from datetime import datetime
from decimal import Decimal
from typing_extensions import (
  Any,
  AsyncIterable,
  AsyncIterator,
  Awaitable,
  Callable,
  Literal,
  Mapping,
  TypeVar,
)
from typed_core.util import StreamManager
from typed_aster.core import timestamp_millis
from typed_aster.futures.market.depth import OrderBookResponse
from typed_aster.futures.streams.schemas import FuturesBookTickerEvent
from typed_aster.schemas import BookTickerEvent, DepthUpdate, ExecutionReport, OrderBook
from typed_aster.futures.user_stream.events import (
  FuturesUserEvent,
  OrderUpdate,
  is_known_futures_user_event,
)
from typed_aster.spot.user_stream.events import SpotUserEvent, is_known_spot_user_event
from tribulnation.sdk.core import MissingData, NetworkError, Subscription
from tribulnation.sdk.market import Book, Settings, Trade
from tribulnation.sdk.util import epoch_time
from ..core import DepthSource, Scope, Shared, wrap_exceptions

T = TypeVar('T')
SOURCE_LEVELS: Mapping[DepthSource, int] = {'depth': 20, 'fast': 5, 'bbo': 1}
"""Levels per side each depth source delivers; REST `depth` trims `'fast'` and `'bbo'`
to the same shape."""
DepthTier = Literal[5, 10, 20]
"""The level counts Aster's partial-depth streams offer."""
DEPTH_TIERS: tuple[DepthTier, ...] = (5, 10, 20)
RENEWAL_INTERVAL = 25 * 60
"""Seconds between keepalives; listen keys expire after 60 minutes."""


def depth_source(settings: Settings, *, levels: int | None = None) -> DepthSource:
  """The `aster.depth_source` setting; unset, `'bbo'` at 1 level and `'depth'` otherwise.

  Args:
    settings: Venue-keyed settings; only the `aster` key is read.
    levels: The stream's requested levels per side.

  Raises:
    ValueError: The setting names no known source.
  """
  default = 'bbo' if levels == 1 else 'depth'
  source = settings.get('aster', {}).get('depth_source', default)
  if source not in SOURCE_LEVELS:
    raise ValueError(
      f'Unknown Aster depth_source {source!r}; expected one of {list(SOURCE_LEVELS)}'
    )
  return source


def depth_tier(levels: int | None) -> DepthTier:
  """The smallest partial-depth tier holding `levels`, capped at the deepest (20).

  Args:
    levels: The requested levels per side; `None` (or above 20) wants the deepest.
  """
  wanted = DEPTH_TIERS[-1] if levels is None else min(levels, DEPTH_TIERS[-1])
  return next(tier for tier in DEPTH_TIERS if tier >= wanted)


def book_feed(
  scope: Scope, source: DepthSource, levels: int | None
) -> tuple[DepthSource, int]:
  """The native feed serving `levels` from `source`, as `(source, levels per side)`.

  `'depth'` subscribes to the smallest partial-depth tier holding `levels`; `'fast'`
  and `'bbo'` have one size. Spot `'depth'` at 5 levels is the `'fast'` feed itself
  (`@depth5@100ms`), so it is named that way and shares its subscription.

  Args:
    scope: The exchange.
    source: The selected depth source.
    levels: The requested levels per side, or `None` for the source's deepest.
  """
  if source == 'depth':
    tier = depth_tier(levels)
    return ('fast', tier) if scope == 'spot' and tier == 5 else ('depth', tier)
  else:
    return source, SOURCE_LEVELS[source]


def book_time(row: DepthUpdate | OrderBook | OrderBookResponse) -> datetime | None:
  """The time a book snapshot was current: its event/output time `E`, else `T`.

  Partial-depth pushes and REST `depth` are full top-N snapshots, not diffs, so each is
  the book as of when Aster produced it (`E`, at or after the transaction time `T` of
  the last change it includes). A message without `E` falls back to `T`; None when
  neither is present.
  """
  time = row.get('E', row.get('T'))
  return None if time is None else epoch_time(time, timestamp_millis)


def parse_book(row: DepthUpdate) -> Book:
  """Convert a partial-depth snapshot; quantities are in base units."""
  return Book(
    bids=[Book.Entry(*r) for r in row['b']],
    asks=[Book.Entry(*r) for r in row['a']],
    time=book_time(row),
  )


def parse_bbo(row: FuturesBookTickerEvent | BookTickerEvent) -> Book:
  """Convert a `bookTicker` push into a one-level book, timed by its transaction time `T`.

  Aster pushes only when the best level changes, so the time is that change's: `T`, else
  the event time `E`; spot pushes may carry neither, leaving it None. A side with a zero
  price or quantity (an empty side) becomes an empty list.
  """
  time = row.get('T', row.get('E'))
  bid = Book.Entry(Decimal(row['b']), Decimal(row['B']))
  ask = Book.Entry(Decimal(row['a']), Decimal(row['A']))
  return Book(
    bids=[bid] if bid.price > 0 and bid.qty > 0 else [],
    asks=[ask] if ask.price > 0 and ask.qty > 0 else [],
    time=None if time is None else epoch_time(time, timestamp_millis),
  )


def parse_fill(row: OrderUpdate | ExecutionReport) -> Trade:
  """Map an event's last fill, not the order's cumulative execution.

  Raises:
    MissingData: The event lacks a last-fill field, or has a fee amount without its
      asset (or vice versa). An incomplete fill is never emitted.
  """
  if 'l' not in row or 'L' not in row or 'T' not in row or 't' not in row:
    raise MissingData(
      'Aster fill lacks its last fill', market_id=row['s'], field='l/L/T/t'
    )
  if 'm' not in row:
    raise MissingData('Aster fill lacks its maker flag', market_id=row['s'], field='m')
  fee = None
  if 'n' in row and 'N' in row:
    fee = Trade.Fee(amount=row['n'], asset=row['N'])
  elif 'n' in row or 'N' in row:
    raise MissingData(
      'Aster fill has an incomplete commission', market_id=row['s'], field='n/N'
    )
  return Trade(
    id=str(row['t']),
    order_id=str(row['i']),
    client_order_id=row['c'] or None,
    price=row['L'],
    qty=row['l'] if row['S'] == 'BUY' else -row['l'],
    time=row['T'],
    maker=row['m'],
    fee=fee,
    details=row,
  )


@wrap_exceptions
async def translated(stream: AsyncIterable[T]) -> AsyncIterator[T]:
  """Translate failures raised while iterating, not only during setup."""
  async for item in stream:
    yield item


def depth_feed(
  shared: Shared,
  scope: Scope,
  symbol: str,
  source: DepthSource,
  *,
  tier: DepthTier = 20,
  keep_latest: bool = False,
) -> StreamManager[Book, Any, Any]:
  """The native stream behind one depth source, parsed into books.

  Every source pushes full per-symbol snapshots (partial depth or `bookTicker`), never
  diffs, so it may keep only the newest unread frame.

  Args:
    shared: The owner of the client.
    scope: The exchange.
    symbol: The native symbol.
    source: Which feed to subscribe to; see `Settings.depth_source`.
    tier: Levels per side of the `'depth'` source's partial-depth stream.
    keep_latest: Drop a frame unread, undecoded and unconverted when a newer one
      arrives first (typed `keep_latest`).
  """
  name = symbol.lower()
  if scope == 'perp':
    streams = shared.client.futures.streams
    if source == 'bbo':
      return streams.book_ticker(name, keep_latest=keep_latest).map(parse_bbo)
    if source == 'fast':
      return streams.partial_depth_speed(
        name, levels=5, speed='100ms', keep_latest=keep_latest
      ).map(parse_book)
    return streams.partial_depth(name, levels=tier, keep_latest=keep_latest).map(
      parse_book
    )
  spot = shared.client.spot.streams
  if source == 'bbo':
    return spot.book_ticker(name, keep_latest=keep_latest).map(parse_bbo)
  levels: DepthTier = 5 if source == 'fast' else tier
  return spot.partial_depth(
    name, levels=levels, speed='100ms', keep_latest=keep_latest
  ).map(parse_book)


@wrap_exceptions
async def connect_books(
  shared: Shared,
  scope: Scope,
  symbol: str,
  source: DepthSource,
  *,
  tier: DepthTier = 20,
  keep_latest: bool = False,
) -> Subscription.Context[Book]:
  """Open one stream per symbol, source and tier, shared by every subscriber.

  Args:
    shared: The owner of the client.
    scope: The exchange.
    symbol: The native symbol.
    source: Which feed to subscribe to.
    tier: Levels per side of the `'depth'` source's partial-depth stream.
    keep_latest: Keep only the newest unread snapshot; see `depth_feed`.
  """
  stream = await depth_feed(
    shared, scope, symbol, source, tier=tier, keep_latest=keep_latest
  )
  return Subscription.Context(
    translated(stream),
    wrap_exceptions(stream.unsubscribe),
    lambda: stream.skipped,
  )


async def with_renewal(
  stream: AsyncIterable[T], renewal: 'asyncio.Task[None]'
) -> AsyncIterator[T]:
  """Fail the stream as soon as its listen-key renewal fails, even while idle."""
  iterator = aiter(stream)
  while True:
    pending = asyncio.ensure_future(anext(iterator))
    try:
      await asyncio.wait((pending, renewal), return_when=asyncio.FIRST_COMPLETED)
      if renewal.done():
        await renewal
        raise NetworkError('Aster listen-key renewal stopped')
      try:
        item = pending.result()
      except StopAsyncIteration:
        return
    finally:
      if not pending.done():
        pending.cancel()
        with suppress(asyncio.CancelledError):
          await pending
    yield item


async def perp_fills(
  events: AsyncIterable[FuturesUserEvent],
) -> AsyncIterator[tuple[str, Trade]]:
  """Keep perpetual trade executions; order-status, account and unmodelled events are
  not fills."""
  async for event in events:
    if not is_known_futures_user_event(event):
      continue
    if event['e'] == 'listenKeyExpired':
      raise NetworkError('Aster listen key expired')
    if event['e'] == 'ORDER_TRADE_UPDATE' and event['o']['x'] == 'TRADE':
      yield event['o']['s'], parse_fill(event['o'])


async def spot_fills(
  events: AsyncIterable[SpotUserEvent],
) -> AsyncIterator[tuple[str, Trade]]:
  """Keep spot trade executions; balance, order-status and unmodelled events are not
  fills."""
  async for event in events:
    if not is_known_spot_user_event(event):
      continue
    if event['e'] == 'executionReport' and event['x'] == 'TRADE':
      yield event['s'], parse_fill(event)


async def keep_alive(shared: Shared, renew: Callable[[], Awaitable[object]]):
  """Renew a listen key until cancelled."""
  while True:
    await asyncio.sleep(RENEWAL_INTERVAL)
    await shared.call(renew)


@wrap_exceptions
async def connect_trades(
  shared: Shared, scope: Scope
) -> Subscription.Context[tuple[str, Trade]]:
  """Lease one account stream per exchange; the lease is released on unsubscribe."""
  stack = AsyncExitStack()
  try:
    if scope == 'perp':
      futures = shared.client.futures
      key = (await shared.call(futures.listen_key.start))['listenKey']
      stack.push_async_callback(shared.call, futures.listen_key.close)
      renew: Callable[[], Awaitable[object]] = futures.listen_key.keepalive
      events = await stack.enter_async_context(futures.user_stream.events(key))
      fills = perp_fills(events)
    else:
      spot = shared.client.spot
      key = (await shared.call(spot.listen_key.start))['listenKey']
      stack.push_async_callback(shared.call, lambda: spot.listen_key.close(key))
      renew = lambda: spot.listen_key.keepalive(key)
      events = await stack.enter_async_context(spot.user_stream.events(key))
      fills = spot_fills(events)
    renewal = asyncio.create_task(keep_alive(shared, renew))

    async def stop_renewal():
      """Reap the renewal task before the lease is closed."""
      renewal.cancel()
      with suppress(asyncio.CancelledError):
        await renewal

    stack.push_async_callback(stop_renewal)
    return Subscription.Context(
      translated(with_renewal(fills, renewal)), wrap_exceptions(stack.aclose)
    )
  except BaseException:
    await stack.aclose()
    raise
