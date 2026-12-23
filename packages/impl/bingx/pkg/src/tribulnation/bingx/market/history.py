"""Candles, personal fills and the fills stream."""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import asyncio

from typing_extensions import AsyncIterable, AsyncIterator, Sequence
from typed_bingx.spot.streams.private.orders import OrderMessage, OrderUpdate
from typed_bingx.spot.trade.fills import SpotFill
from tribulnation.sdk.core import ApiError, MissingData, OverflowPolicy
from tribulnation.sdk.market import (
  Candle,
  CandleInterval,
  ExchangeTrade,
  Trade,
  candle_windows,
)

from ..core import Shared
from .common import signed

CANDLE_INTERVALS = frozenset[CandleInterval](('1m', '5m', '15m', '1h', '4h', '1d'))
CANDLE_PAGE = 1000
"""Most candles one request returns at every interval."""
FILLS_LIMIT = 1000
"""The documented maximum of fills to ask for."""
FULL_FILLS = 500
"""A reply with this many fills may be cut: BingX documents both 500 and 1000 as the most
it returns."""
FILLS_KEPT = timedelta(days=7)
"""How far back BingX serves fills."""
LATE = timedelta(minutes=1)
"""How much older than `FILLS_KEPT` a start may be, for one computed just before the call."""
FILLS_PAUSE = 0.2
"""Seconds between two reads of fills: BingX allows 5 a second."""
MILLISECOND = timedelta(milliseconds=1)
"""The resolution of BingX's times."""


async def candles(
  shared: Shared,
  symbol: str,
  interval: CandleInterval,
  start: datetime,
  end: datetime,
) -> AsyncIterable[Sequence[Candle]]:
  """Trade candles opening in `[start, end)`, oldest first.

  `time_zone` is always sent: by default BingX opens days at 16:00 UTC.
  """
  for lower, upper in candle_windows(start, end, interval, size=CANDLE_PAGE):
    found = await shared.call(
      lambda: shared.client.spot.market.klines(
        symbol,
        interval=interval,
        start_time=lower,
        end_time=upper - MILLISECOND,  # BingX includes it
        time_zone=0,
        limit=CANDLE_PAGE,
      )
    )
    rows = [
      Candle(
        time=time,
        open=open,
        high=high,
        low=low,
        close=close,
        volume=volume,
        quote_volume=quote_volume,
      )
      for time, open, high, low, close, volume, _, quote_volume in reversed(found)
      if lower <= time < upper
    ]
    if rows:
      yield rows


def parse_fill(row: SpotFill) -> Trade:
  """A fill from the account's history, which has no client order ID. BingX writes a paid
  fee as negative."""
  return Trade(
    id=str(row['id']),
    order_id=str(row['orderId']),
    price=row['price'],
    qty=row['qty'] if row['isBuyer'] else -row['qty'],
    time=row['time'],
    maker=row['isMaker'],
    fee=Trade.Fee(amount=-row['commission'], asset=row['commissionAsset']),
    details=row,
  )


def parse_stream_fill(row: OrderUpdate) -> Trade:
  """The fill an order event reports.

  Raises:
    MissingData: BingX does not say whether it was as maker.
  """
  if 'm' not in row:
    raise MissingData(
      f'BingX sent a fill of {row["s"]} without its maker flag',
      market_id=row['s'],
      field='m',
    )
  return Trade(
    id=str(row['t']) if 't' in row else None,
    order_id=str(row['i']),
    client_order_id=row.get('C') or None,
    price=row['L'],
    qty=signed(row['l'], row['S']),
    time=row['T'],
    maker=row['m'],
    fee=Trade.Fee(amount=-row['n'], asset=row['N']),
    details=row,
  )


async def trades_history(
  shared: Shared, symbol: str | None, start: datetime, end: datetime
) -> AsyncIterable[Sequence[Trade]]:
  """The account's fills with `start <= time <= end`, oldest first; exchange-wide rows are
  `ExchangeTrade`s.

  BingX does not page. A range whose reply may be cut is read again in two halves.

  Raises:
    ValueError: `start` is more than 7 days ago, further than BingX serves. Up to a
      minute more is read from 7 days ago.
    ApiError: One millisecond has more fills than BingX returns.
  """
  oldest = datetime.now(timezone.utc) - FILLS_KEPT
  if start < oldest - LATE:
    raise ValueError(f'BingX serves fills of the last 7 days only, not from {start}')
  start = max(start, oldest)
  ranges = [(whole_millisecond(start), whole_millisecond(end))]
  while ranges:
    lower, upper = ranges.pop()
    found = await shared.call(
      lambda: shared.client.spot.trade.fills(
        symbol, start_time=lower, end_time=upper, limit=FILLS_LIMIT
      )
    )
    if len(found['fills']) < FULL_FILLS:
      fills = [row for row in found['fills'] if start <= row['time'] <= end]
      if symbol is None:
        rows = [
          ExchangeTrade(**vars(parse_fill(row)), market_id=row['symbol'])
          for row in fills
        ]
      else:
        rows = [parse_fill(row) for row in fills]
      if rows:
        yield rows
    elif lower == upper:
      raise ApiError(f'BingX has more fills at {lower} than it returns')
    else:
      middle = lower + (upper - lower) // MILLISECOND // 2 * MILLISECOND
      ranges += [(middle + MILLISECOND, upper), (lower, middle)]
    if ranges:
      await asyncio.sleep(FILLS_PAUSE)


def whole_millisecond(time: datetime) -> datetime:
  """`time` rounded down to BingX's resolution."""
  return time.replace(microsecond=time.microsecond // 1000 * 1000)


@asynccontextmanager
async def trades_stream(
  shared: Shared, symbol: str, *, queue_size: int, overflow: OverflowPolicy
):
  """Fan out the account's new fills, filtered to one market.

  The bounded queue holds every market's order events, since they share one upstream.
  """

  async def fills(stream: AsyncIterable[OrderMessage]) -> AsyncIterator[Trade]:
    """The market's fills. A `TRADE` event may come without one."""
    async for message in stream:
      row = message['data']
      if row['s'] == symbol and row['x'] == 'TRADE' and row['l'] > 0:
        yield parse_stream_fill(row)

  source = shared.orders
  async with source.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield fills(stream)
