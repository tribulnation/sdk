"""Candles, personal fills, funding payments and the fills stream."""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from functools import partial
import asyncio

from typing_extensions import (
  AsyncIterable,
  AsyncIterator,
  Awaitable,
  Callable,
  Sequence,
  TypeVar,
)
from typed_bingx.spot.streams.private.orders import OrderMessage, OrderUpdate
from typed_bingx.spot.trade.fills import SpotFill
from typed_bingx.swap.account.income import SwapIncome
from typed_bingx.swap.trade.fills import Fill
from tribulnation.sdk.core import ApiError, MissingData, OverflowPolicy
from tribulnation.sdk.market import (
  Candle,
  CandleInterval,
  ExchangeFundingPayment,
  ExchangeTrade,
  FundingPayment,
  FundingRate,
  Trade,
  candle_windows,
)

from ..core import PAUSE, Shared
from .common import Coin, signed

T = TypeVar('T')
S = TypeVar('S')

CANDLE_INTERVALS = frozenset[CandleInterval](('1m', '5m', '15m', '1h', '4h', '1d'))
CANDLE_PAGE = 1000
"""Most candles one request returns at every interval."""
LIMIT = 1000
"""The documented maximum of fills, funding payments or funding rates to ask for."""
FULL_FILLS = 500
"""A reply with this many spot fills may be cut: BingX documents both 500 and 1000 as the
most it returns."""
FILLS_KEPT = timedelta(days=7)
"""How far back BingX serves fills."""
FUNDING_KEPT = timedelta(days=93)
"""How far back BingX serves funding payments: 3 months."""
MILLISECOND = timedelta(milliseconds=1)
"""The resolution of BingX's times."""
SECOND = timedelta(seconds=1)
"""The resolution of the bounds of BingX's funding payments."""
EPOCH = datetime.fromtimestamp(0, timezone.utc)


async def candles(
  read: Callable[[datetime, datetime], Awaitable[Sequence[Candle]]],
  interval: CandleInterval,
  start: datetime,
  end: datetime,
) -> AsyncIterable[Sequence[Candle]]:
  """Trade candles opening in `[start, end)`, oldest first. `read` answers one window,
  newest first."""
  for lower, upper in candle_windows(start, end, interval, size=CANDLE_PAGE):
    found = await read(lower, upper)
    rows = [candle for candle in reversed(found) if lower <= candle.time < upper]
    if rows:
      yield rows


async def spot_candles(
  shared: Shared,
  symbol: str,
  interval: CandleInterval,
  lower: datetime,
  upper: datetime,
) -> Sequence[Candle]:
  """One window of a pair's candles. `time_zone` is always sent: by default BingX opens
  days at 16:00 UTC."""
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
  return [
    Candle(
      time=time,
      open=open,
      high=high,
      low=low,
      close=close,
      volume=volume,
      quote_volume=quote_volume,
    )
    for time, open, high, low, close, volume, _, quote_volume in found
  ]


async def perp_candles(
  shared: Shared,
  symbol: str,
  interval: CandleInterval,
  lower: datetime,
  upper: datetime,
) -> Sequence[Candle]:
  """One window of a contract's candles, which have no quote volume."""
  found = await shared.call(
    lambda: shared.client.swap.market.klines(
      symbol,
      interval=interval,
      start_time=lower,
      end_time=upper,  # BingX leaves it out
      time_zone=0,
      limit=CANDLE_PAGE,
    )
  )
  return [
    Candle(
      time=row['time'],
      open=row['open'],
      high=row['high'],
      low=row['low'],
      close=row['close'],
      volume=row['volume'],
    )
    for row in found
  ]


async def funding_rates(
  shared: Shared, symbol: str, start: datetime | None, end: datetime | None
) -> AsyncIterable[Sequence[FundingRate]]:
  """A contract's settled funding rates in `[start, end]`, newest first.

  An empty page is asked for twice: BingX was once seen to answer `null` for one with
  rows.
  """

  async def ask(
    fetch: Callable[[], Awaitable[tuple[Sequence[T], S]]],
  ) -> tuple[Sequence[T], S]:
    """One page, asked for again when it is empty."""
    page = await shared.call(fetch)
    return page if page[0] else await shared.call(fetch)

  pages = shared.client.swap.market.funding_rate_paged(
    symbol, start_time=start, end_time=end, limit=LIMIT
  )
  async for page in pages.via(ask):
    yield [
      FundingRate(rate=row['fundingRate'], time=row['fundingTime']) for row in page
    ]


async def in_halves(
  reads: Sequence[Callable[[datetime, datetime], Awaitable[Sequence[T] | None]]],
  start: datetime,
  end: datetime,
  *,
  time: Callable[[T], datetime],
  kept: timedelta,
  resolution: timedelta,
) -> AsyncIterable[Sequence[T]]:
  """What BingX still has of `[start, end]`, from each of `reads` in turn, oldest first.

  BingX does not page these calls. A range whose reply may be cut is read again in two
  halves.

  Args:
    reads: Each answers the range between two bounds, both included, or `None` when the
      reply may be cut.
    start: Inclusive start.
    end: Inclusive end.
    time: When a row happened.
    kept: How far back BingX serves them: an earlier `start` begins there.
    resolution: The bounds sent are whole multiples of it.

  Raises:
    ApiError: The shortest range has more than BingX returns.
  """
  start = max(start, datetime.now(timezone.utc) - kept)
  if start > end:
    return
  first, last = (bound - (bound - EPOCH) % resolution for bound in (start, end))
  ranges = [(read, first, last) for read in reversed(reads)]
  while ranges:
    read, lower, upper = ranges.pop()
    found = await read(lower, upper)
    if found is not None:
      rows = [row for row in found if start <= time(row) <= end]
      if rows:
        yield sorted(rows, key=time)
    elif lower == upper:
      raise ApiError(f'BingX has more fills or payments at {lower} than it returns')
    else:
      middle = lower + (upper - lower) // resolution // 2 * resolution
      ranges += [(read, middle + resolution, upper), (read, lower, middle)]
    if ranges:
      await asyncio.sleep(PAUSE)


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


def parse_perp_fill(row: Fill) -> Trade:
  """A perpetual's fill from the account's history. BingX writes a paid fee as
  negative."""
  return Trade(
    id=row['tradeId'],
    order_id=row['orderId'],
    client_order_id=row['clientOrderId'] or None,
    price=row['price'],
    qty=signed(row['qty'], row['side']),
    time=row['filledTime'],
    maker=row['role'] == 'maker',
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
  """The spot account's fills of the last 7 days with `start <= time <= end`, oldest
  first; exchange-wide rows are `ExchangeTrade`s."""

  async def read(lower: datetime, upper: datetime) -> Sequence[SpotFill] | None:
    """The fills between two bounds, both included."""
    found = await shared.call(
      lambda: shared.client.spot.trade.fills(
        symbol, start_time=lower, end_time=upper, limit=LIMIT
      )
    )
    return found['fills'] if len(found['fills']) < FULL_FILLS else None

  async for rows in in_halves(
    [read],
    start,
    end,
    time=lambda row: row['time'],
    kept=FILLS_KEPT,
    resolution=MILLISECOND,
  ):
    if symbol is None:
      yield [exchange_trade(parse_fill(row), row['symbol']) for row in rows]
    else:
      yield [parse_fill(row) for row in rows]


async def perp_trades_history(
  shared: Shared,
  symbol: str | None,
  coins: Sequence[Coin],
  start: datetime,
  end: datetime,
) -> AsyncIterable[Sequence[Trade]]:
  """The perpetual account's fills of the last 7 days with `start <= time <= end`, oldest
  first within each settlement coin; exchange-wide rows are `ExchangeTrade`s."""

  async def read(coin: Coin, lower: datetime, upper: datetime) -> Sequence[Fill] | None:
    """The fills between two bounds, both included. BingX leaves the start out, and
    without a coin it answers USDT only."""
    found = await shared.call(
      lambda: shared.client.swap.trade.fills(
        symbol,
        currency=None if shared.demo else coin,
        start_ts=lower - MILLISECOND,
        end_ts=upper,
        page_size=LIMIT,
      )
    )
    rows = found['fill_history_orders']
    return rows if found['total'] <= len(rows) < LIMIT else None

  async for rows in in_halves(
    [partial(read, coin) for coin in coins],
    start,
    end,
    time=lambda row: row['filledTime'],
    kept=FILLS_KEPT,
    resolution=MILLISECOND,
  ):
    if symbol is None:
      yield [exchange_trade(parse_perp_fill(row), row['symbol']) for row in rows]
    else:
      yield [parse_perp_fill(row) for row in rows]


async def funding_payments(
  shared: Shared,
  symbol: str | None,
  coins: Sequence[Coin],
  start: datetime,
  end: datetime,
) -> AsyncIterable[Sequence[FundingPayment]]:
  """The account's funding payments of the last 3 months with `start <= time <= end`,
  positive when received, oldest first within each settlement coin; exchange-wide rows are
  `ExchangeFundingPayment`s."""

  async def read(
    coin: Coin, lower: datetime, upper: datetime
  ) -> Sequence[SwapIncome] | None:
    """The payments from one whole second to the end of another. BingX leaves the end out,
    and without a coin it answers USDT only."""
    found = await shared.call(
      lambda: shared.client.swap.account.income(
        symbol,
        currency=None if shared.demo else coin,
        income_type='FUNDING_FEE',
        start_time=lower,
        end_time=upper + SECOND,
        limit=LIMIT,
      )
    )
    rows = found or []
    return rows if len(rows) < LIMIT else None

  async for rows in in_halves(
    [partial(read, coin) for coin in coins],
    start,
    end,
    time=lambda row: row['time'],
    kept=FUNDING_KEPT,
    resolution=SECOND,
  ):
    if symbol is None:
      yield [
        ExchangeFundingPayment(
          amount=row['income'], time=row['time'], market_id=row['symbol']
        )
        for row in rows
      ]
    else:
      yield [FundingPayment(amount=row['income'], time=row['time']) for row in rows]


def exchange_trade(trade: Trade, symbol: str) -> ExchangeTrade:
  """The fill with its market."""
  return ExchangeTrade(**vars(trade), market_id=symbol)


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
