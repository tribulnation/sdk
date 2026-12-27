"""Candles, funding rates and payments, the account's fills and their stream."""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from typing_extensions import AsyncIterable, AsyncIterator, Sequence
from typed_ondo_perps.streams.private.fills import FillsUpdate
from typed_ondo_perps.streams.spot_private.fills import SpotFillsUpdate
from tribulnation.sdk.core import OverflowPolicy
from tribulnation.sdk.market import (
  Candle,
  CandleInterval,
  ExchangeFundingPayment,
  ExchangeTrade,
  FundingRate,
  Trade,
  candle_windows,
)

from ..core import Kind, Shared
from .common import parse_trade

RESOLUTIONS: dict[CandleInterval, str] = {
  '1m': '1',
  '5m': '5',
  '15m': '15',
  '1h': '60',
  '4h': '240',
  '1d': '1D',
}
"""What Ondo Perps calls each candle interval it serves."""
CANDLES = 4999
"""Candles per request: Ondo Perps refuses more than 5000, and on spot adds the one at the
end."""
PAGE = 1000
"""Rows per page of the other histories."""
MILLISECOND = timedelta(milliseconds=1)
"""The resolution of the time filters."""


async def candles(
  shared: Shared,
  market: str,
  kind: Kind,
  interval: CandleInterval,
  start: datetime,
  end: datetime,
) -> AsyncIterable[Sequence[Candle]]:
  """Trade candles opening in `[start, end)`, oldest first.

  From Ondo Perps' TradingView call, which needs no API key. It names markets without the
  dash and answers an unknown one with no candles. Left out are the ones it adds: not opened
  yet, or from before the market's first trade, priced zero.
  """
  api = shared.client.market_data if kind == 'perp' else shared.client.spot.market_data
  for lower, upper in candle_windows(start, end, interval, size=CANDLES):
    # Times are sent in whole seconds, and a perpetual's candle opening at `to` is not.
    to = upper + timedelta(microseconds=-upper.microsecond % 1_000_000)
    found = await shared.call(
      lambda: api.history(
        symbol=market.replace('-', ''),
        resolution=RESOLUTIONS[interval],
        from_=lower,
        to=to,
      )
    )
    opened = min(upper, datetime.now(timezone.utc))
    rows = [
      Candle(
        time=time,
        open=Decimal(str(open)),
        high=Decimal(str(high)),
        low=Decimal(str(low)),
        close=Decimal(str(close)),
        volume=Decimal(str(volume)),
      )
      for time, open, high, low, close, volume in zip(
        found.get('t', []),
        found.get('o', []),
        found.get('h', []),
        found.get('l', []),
        found.get('c', []),
        found.get('v', []),
        strict=True,
      )
      if lower <= time < opened and open
    ]
    if rows:
      yield rows


async def funding_rates(
  shared: Shared, market: str, start: datetime | None, end: datetime | None
) -> AsyncIterable[Sequence[FundingRate]]:
  """Paid hourly rates with `start <= time <= end`, newest first."""
  pages = shared.client.funding_rate.history_paged(
    market=market,
    limit=PAGE,
    start_time=start,
    end_time=None if end is None else end + MILLISECOND,
  )
  async for page in pages.via(shared.call):
    rows = [
      FundingRate(rate=r['fundingRate'], time=r['time'])
      for r in page
      if (start is None or start <= r['time']) and (end is None or r['time'] <= end)
    ]
    if rows:
      yield rows


async def funding_payments(
  shared: Shared, market: str | None, start: datetime, end: datetime
) -> AsyncIterable[Sequence[ExchangeFundingPayment]]:
  """The account's funding with `start <= time <= end`, newest first, positive when
  received, in USDC; of every market if `market` is `None`."""
  pages = shared.client.funding_rate.payments_paged(
    market=market, limit=PAGE, start_time=start, end_time=end + MILLISECOND
  )
  async for page in pages.via(shared.call):
    rows = [
      ExchangeFundingPayment(amount=r['amount'], time=r['time'], market_id=r['market'])
      for r in page
      if start <= r['time'] <= end
    ]
    if rows:
      yield rows


async def trades_history(
  shared: Shared, market: str | None, kind: Kind, start: datetime, end: datetime
) -> AsyncIterable[Sequence[ExchangeTrade]]:
  """The account's fills of one kind with `start <= time <= end`, newest first; of every
  market if `market` is `None`."""
  if kind == 'perp':
    pages = shared.client.fills.list_paged(
      market=market, limit=PAGE, start_time=start, end_time=end + MILLISECOND
    )
  else:
    pages = shared.client.spot.trading.fills_paged(
      market=market, limit=PAGE, start_time=start, end_time=end + MILLISECOND
    )
  async for page in pages.via(shared.call):
    rows = [
      ExchangeTrade(**vars(parse_trade(f, kind)), market_id=f['market'])
      for f in page
      if start <= f['time'] <= end
    ]
    if rows:
      yield rows


@asynccontextmanager
async def trades_stream(
  shared: Shared, market: str, kind: Kind, *, queue_size: int, overflow: OverflowPolicy
):
  """Fan out the account's new fills of one kind, filtered to one market.

  The bounded queue holds every market's fills, since they share one upstream.

  Raises:
    NetworkError: While iterating: the connection dropped, or a fill may be missing.
      Read the history to find out.
  """

  async def trades(
    stream: AsyncIterable[FillsUpdate | SpotFillsUpdate],
  ) -> AsyncIterator[Trade]:
    """The market's fills."""
    async for update in stream:
      for f in update['data']:
        if f['market'] == market:
          yield parse_trade(f, kind)

  fills = shared.perp_fills if kind == 'perp' else shared.spot_fills
  async with fills.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield trades(stream)
