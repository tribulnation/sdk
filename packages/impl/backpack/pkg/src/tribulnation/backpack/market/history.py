"""Candles, funding rates and payments, personal fills and the fills stream."""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from typing_extensions import AsyncIterable, AsyncIterator, Literal, Sequence
from typed_backpack.streams.private.order_update import OrderUpdate
from tribulnation.sdk.core import OverflowPolicy
from tribulnation.sdk.market import (
  Candle,
  CandleInterval,
  ExchangeFundingPayment,
  ExchangeTrade,
  FundingPayment,
  FundingRate,
  Trade,
  candle_width,
  candle_windows,
)

from ..core import Shared
from .common import parse_fill, parse_fill_event

CANDLE_INTERVALS = frozenset[CandleInterval](('1m', '5m', '15m', '1h', '4h', '1d'))
CANDLES = 2000
"""The most candles one request may cover."""
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
"""Where the candle grid starts."""
MILLISECOND = timedelta(milliseconds=1)
"""The resolution of the fill bounds."""
PAGE = 1000
"""Rows per page of the account's history, Backpack's maximum."""
RATES_PAGE = 10_000
"""Rows per page of the funding rates, Backpack's maximum."""


async def candles(
  shared: Shared,
  symbol: str,
  interval: CandleInterval,
  start: datetime,
  end: datetime,
) -> AsyncIterable[Sequence[Candle]]:
  """Trade candles opening in `[start, end)`, oldest first. Backpack fills a period without
  trades with a flat candle at the previous close, which is left out.

  Backpack rounds a bound to the nearest candle, so the request's are whole candles.
  """
  width = candle_width(interval)
  for lower, upper in candle_windows(start, end, interval, size=CANDLES):
    found = await shared.call(
      lambda: shared.client.markets.klines(
        symbol,
        interval=interval,
        start_time=lower - (lower - EPOCH) % width,
        end_time=upper + (EPOCH - upper) % width,
      )
    )
    rows: list[Candle] = []
    for c in found:
      o, h, l, close = c.get('open'), c.get('high'), c.get('low'), c.get('close')
      if (
        c['trades'] > 0
        and lower <= c['start'] < upper
        and o is not None
        and h is not None
        and l is not None
        and close is not None
      ):
        rows.append(
          Candle(
            time=c['start'],
            open=o,
            high=h,
            low=l,
            close=close,
            volume=c['volume'],
            quote_volume=c['quoteVolume'],
            trades=c['trades'],
          )
        )
    if rows:
      yield rows


async def funding_rates(
  shared: Shared, symbol: str, start: datetime | None, end: datetime | None
) -> AsyncIterable[Sequence[FundingRate]]:
  """Paid rates with `start <= time <= end`, newest first. Backpack lists the running
  interval first, its rate still an estimate: it is left out. A new interval shifts the
  rows between pages, so those already seen are skipped."""
  now = datetime.now(timezone.utc)
  last = now if end is None else min(end, now)
  pages = shared.client.futures.funding_interval_rates_paged(symbol, limit=RATES_PAGE)
  async for page in pages.via(shared.call):
    rows = [
      FundingRate(rate=r['fundingRate'], time=r['intervalEndTimestamp'])
      for r in page
      if (start is None or start <= r['intervalEndTimestamp'])
      and r['intervalEndTimestamp'] <= last
    ]
    if rows:
      yield rows
      last = rows[-1].time - timedelta(microseconds=1)
    if start is not None and page and page[-1]['intervalEndTimestamp'] < start:
      break


async def funding_payments(
  shared: Shared, symbol: str | None, start: datetime, end: datetime
) -> AsyncIterable[Sequence[FundingPayment]]:
  """The account's funding with `start <= time <= end`, oldest first, positive when
  received, in USDC; exchange-wide rows are `ExchangeFundingPayment`s.

  Backpack does not filter by time, so this pages through every payment up to `end`. Oldest
  first, a payment made meanwhile does not shift the pages.
  """
  pages = shared.client.position.funding_payments_paged(
    symbol, limit=PAGE, sort_direction='Asc'
  )
  async for page in pages.via(shared.call):
    found = [r for r in page if start <= r['intervalEndTimestamp'] <= end]
    if symbol is None:
      rows = [
        ExchangeFundingPayment(
          amount=r['quantity'], time=r['intervalEndTimestamp'], market_id=r['symbol']
        )
        for r in found
      ]
    else:
      rows = [
        FundingPayment(amount=r['quantity'], time=r['intervalEndTimestamp'])
        for r in found
      ]
    if rows:
      yield rows
    if page and page[-1]['intervalEndTimestamp'] > end:
      break


async def trades_history(
  shared: Shared,
  symbol: str | None,
  kind: Literal['SPOT', 'PERP'],
  start: datetime,
  end: datetime,
) -> AsyncIterable[Sequence[Trade]]:
  """The account's fills with `start <= time <= end`, oldest first, liquidations included;
  exchange-wide rows are `ExchangeTrade`s. Oldest first, a new fill does not shift the
  pages."""
  pages = shared.client.order.fills_paged(
    from_=start,
    to=end + MILLISECOND,
    symbol=symbol,
    limit=PAGE,
    market_type=[kind],
    sort_direction='Asc',
  )
  async for page in pages.via(shared.call):
    found = [f for f in page if start <= f['timestamp'] <= end]
    if symbol is None:
      rows = [
        ExchangeTrade(**vars(parse_fill(f)), market_id=f['symbol']) for f in found
      ]
    else:
      rows = [parse_fill(f) for f in found]
    if rows:
      yield rows


@asynccontextmanager
async def trades_stream(
  shared: Shared, symbol: str, *, queue_size: int, overflow: OverflowPolicy
):
  """Fan out the account's new fills, filtered to one market, without those of an isolated
  position.

  The bounded queue holds every market's order events, since they share one upstream.
  """

  async def fills(stream: AsyncIterable[OrderUpdate]) -> AsyncIterator[Trade]:
    """The market's fills."""
    async for event in stream:
      isolated = event.get('A') == 'Isolated'
      if event['s'] == symbol and event['e'] == 'orderFill' and not isolated:
        yield parse_fill_event(event)

  async with shared.orders.subscribe(
    queue_size=queue_size, overflow=overflow
  ) as stream:
    yield fills(stream)
