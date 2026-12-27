"""Historical candles and funding rates."""

from datetime import datetime, timedelta

from typing_extensions import AsyncIterator, Literal, Mapping, Sequence
from tribulnation.sdk import ApiError
from tribulnation.sdk.market import (
  Candle,
  CandleInterval,
  FundingRate,
  candle_width,
  candle_windows,
)

from ..core import Shared

STEPS: Mapping[CandleInterval, Literal[60, 300, 900, 3600, 14400, 86400]] = {
  '1m': 60,
  '5m': 300,
  '15m': 900,
  '1h': 3600,
  '4h': 14400,
  '1d': 86400,
}
"""The length in seconds that requests take for each interval."""
CANDLE_INTERVALS = frozenset(STEPS)
CANDLE_PAGE = 1000
"""Most candles one request returns."""


async def candles(
  shared: Shared, name: str, interval: CandleInterval, start: datetime, end: datetime
) -> AsyncIterator[Sequence[Candle]]:
  """Trade candles opening in `[start, end)`, oldest first.

  A request returns the `limit` candles up to the one containing its `end`, counting
  those that do not exist yet. So each window asks for as many as can open in it, and
  the walk goes on after an empty one.
  """
  symbol = (await shared.row(name))['market_symbol']
  width = candle_width(interval)
  for lower, upper in candle_windows(start, end, interval, size=CANDLE_PAGE):
    reply = await shared.call(
      lambda: shared.client.market.ohlc(
        symbol,
        step=STEPS[interval],
        limit=-((lower - upper) // width),  # rounded up
        # The last whole second before `upper`, which is exclusive.
        end=(upper - timedelta(microseconds=1)).replace(microsecond=0),
      )
    )
    page = [
      Candle(
        time=c['timestamp'],
        open=c['open'],
        high=c['high'],
        low=c['low'],
        close=c['close'],
        volume=c['volume'],
      )
      for c in reply['data']['ohlc']
      if lower <= c['timestamp'] < upper
    ]
    if page:
      yield page


async def funding_rates(
  shared: Shared, name: str, start: datetime | None, end: datetime | None
) -> AsyncIterator[Sequence[FundingRate]]:
  """Charged rates with `start <= time <= end`, newest first. A positive rate is expected
  to mean that longs pay, which no account has confirmed.

  Bitstamp answers a range without charges with an error, which has no code but always
  the same message: it becomes an empty history. Any other error raises.
  """
  symbol = (await shared.row(name))['market_symbol']
  pages = shared.client.market.funding_rate_history_paged(
    symbol, since_timestamp=start, until_timestamp=end
  ).via(shared.call)
  no_charges = {'message': f'Cannot fetch funding rate history for market {name}'}
  try:
    async for page in pages:
      rates = [
        FundingRate(rate=row['funding_rate'], time=row['timestamp'])
        for row in reversed(page)
        if start is None or start <= row['timestamp']  # requests take whole seconds
      ]
      if rates:
        yield rates
  except ApiError as e:
    if e.args != (400, no_charges):
      raise
