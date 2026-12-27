"""Candles, funding rates and payments, personal fills and the fills stream."""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from typing_extensions import AsyncIterable, AsyncIterator, Iterator, Sequence
from typed_pacifica.schemas import InstrumentType
from typed_pacifica.streams.account_trades import Payload as Fills
from tribulnation.sdk.core import OverflowPolicy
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

from ..core import Shared
from .common import parse_stream_trade, parse_trade

CANDLE_INTERVALS = frozenset[CandleInterval](('1m', '5m', '15m', '1h', '4h', '1d'))
PAGE = 4000
"""Rows per page, Pacifica's maximum, and the longest candle range it serves."""
TRADES_WINDOW = timedelta(days=30)
"""The longest range one trade history walk may cover. Its `end_time` is exclusive: a fill
at exactly that millisecond is not returned (mainnet, 2026-12-23)."""
MILLISECOND = timedelta(milliseconds=1)
"""The resolution of Pacifica's times."""


async def candles(
  shared: Shared,
  symbol: str,
  interval: CandleInterval,
  start: datetime,
  end: datetime,
) -> AsyncIterable[Sequence[Candle]]:
  """Trade candles opening in `[start, end)`, oldest first. Pacifica counts both sides
  of each trade in the volume, so half of it is what changed hands."""
  for lower, upper in candle_windows(start, end, interval, size=PAGE):
    found = await shared.call(
      lambda: shared.client.markets.candles(
        symbol,
        interval=interval,
        start_time=lower,
        end_time=upper - timedelta(microseconds=1),
        limit=PAGE,
      )
    )
    rows = [
      Candle(
        time=c['t'],
        open=c['o'],
        high=c['h'],
        low=c['l'],
        close=c['c'],
        volume=c['v'] / 2,
      )
      for c in found
      if lower <= c['t'] < upper
    ]
    if rows:
      yield rows


async def funding_rates(
  shared: Shared, symbol: str, start: datetime | None, end: datetime | None
) -> AsyncIterable[Sequence[FundingRate]]:
  """Paid hourly rates with `start <= time <= end`, newest first.

  A record taken as funding is paid holds the rate of that payment in
  `next_funding_rate`; its `funding_rate` is the rate of the hour before.
  """
  pages = shared.client.markets.historical_funding_paged(symbol=symbol, limit=PAGE)
  async for page in pages.via(shared.call):
    rows = [
      FundingRate(rate=r['next_funding_rate'], time=r['created_at'])
      for r in page
      if (start is None or start <= r['created_at'])
      and (end is None or r['created_at'] <= end)
    ]
    if rows:
      yield rows
    if start is not None and page[-1]['created_at'] < start:
      break


async def funding_payments(
  shared: Shared, symbol: str | None, start: datetime, end: datetime
) -> AsyncIterable[Sequence[FundingPayment]]:
  """The account's funding with `start <= time <= end`, newest first, positive when
  received, in USDC; exchange-wide rows are `ExchangeFundingPayment`s.

  Pacifica filters neither by market nor by time, so this pages through the account's
  whole funding from now back to `start`.
  """
  account = shared.require_account()
  pages = shared.client.account.funding_history_paged(account=account, limit=PAGE)
  async for page in pages.via(shared.call):
    found = [r for r in page if start <= r['created_at'] <= end]
    if symbol is None:
      rows = [
        ExchangeFundingPayment(
          amount=r['payout'], time=r['created_at'], market_id=r['symbol']
        )
        for r in found
      ]
    else:
      rows = [
        FundingPayment(amount=r['payout'], time=r['created_at'])
        for r in found
        if r['symbol'] == symbol
      ]
    if rows:
      yield rows
    if page[-1]['created_at'] < start:
      break


def trade_windows(
  start: datetime, end: datetime
) -> Iterator[tuple[datetime, datetime]]:
  """Adjacent `[lower, upper)` windows covering `[start, end]`, newest first."""
  upper = end + MILLISECOND
  while start < upper:
    lower = max(start, upper - TRADES_WINDOW)
    yield lower, upper
    upper = lower


async def trades_history(
  shared: Shared,
  symbol: str | None,
  kind: InstrumentType,
  start: datetime,
  end: datetime,
) -> AsyncIterable[Sequence[Trade]]:
  """The account's fills with `start <= time <= end`, newest first; exchange-wide rows
  are `ExchangeTrade`s, of the markets of `kind`. A delisted market counts as a
  perpetual.

  Raises:
    ValueError: `symbol` is a market of the other kind.
  """
  account = shared.require_account()
  spot = await shared.spot_assets()
  if symbol is not None and (symbol in spot) != (kind == 'spot'):
    raise ValueError(f'Unknown Pacifica {kind} market: {symbol!r}')
  for lower, upper in trade_windows(start, end):
    pages = shared.client.account.trade_history_paged(
      account=account, symbol=symbol, start_time=lower, end_time=upper, limit=PAGE
    )
    async for page in pages.via(shared.call):
      found = [t for t in page if start <= t['created_at'] <= end]
      if symbol is None:
        rows = [
          ExchangeTrade(
            **vars(parse_trade(t, spot.get(t['symbol']))), market_id=t['symbol']
          )
          for t in found
          if (t['symbol'] in spot) == (kind == 'spot')
        ]
      else:
        rows = [parse_trade(t, spot.get(symbol)) for t in found]
      if rows:
        yield rows


@asynccontextmanager
async def trades_stream(
  shared: Shared, symbol: str, *, queue_size: int, overflow: OverflowPolicy
):
  """Fan out the account's new fills, filtered to one market.

  The bounded queue holds every market's fills, since they share one upstream.
  """
  base = (await shared.spot_assets()).get(symbol)

  async def fills(stream: AsyncIterable[Fills]) -> AsyncIterator[Trade]:
    """The market's fills, as `Trade`s."""
    async for rows in stream:
      for row in rows:
        if row['s'] == symbol:
          yield parse_stream_trade(row, base)

  async with shared.fills.subscribe(queue_size=queue_size, overflow=overflow) as stream:
    yield fills(stream)
