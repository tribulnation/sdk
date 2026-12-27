"""Candles and funding rates."""

from datetime import datetime, timedelta

from typing_extensions import AsyncIterable, Sequence
from tribulnation.sdk.market import Candle, CandleInterval, FundingRate, candle_windows

from ..core import Kind, Shared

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
"""Candles per request: Ondo Perps refuses more than 5000, and adds the one at the end."""
PAGE = 1000
"""Funding rates per page."""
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
  """Trade candles opening in `[start, end)`, oldest first."""
  api = shared.client.market_data if kind == 'perp' else shared.client.spot.market_data
  for lower, upper in candle_windows(start, end, interval, size=CANDLES):
    found = await shared.call(
      lambda: api.candles(
        market=market,
        resolution=RESOLUTIONS[interval],
        from_=lower,
        to=upper,
      )
    )
    rows = [
      Candle(
        time=c['startTime'],
        open=c['open'],
        high=c['high'],
        low=c['low'],
        close=c['close'],
        volume=c['volume'],
      )
      for c in found
      if lower <= c['startTime'] < upper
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
