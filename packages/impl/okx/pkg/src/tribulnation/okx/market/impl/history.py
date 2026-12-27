"""Paged reads: candles, funding and the account's fills. Each page is one request that a
caller's retries repeat alone."""

from datetime import datetime, timedelta, timezone

from typing_extensions import AsyncIterator, Literal, Mapping, Sequence
from typed_core import PaginatedResponse
from typed_okx.account.schemas import AccountBill
from typed_okx.trade.schemas import Fill
from tribulnation.sdk.market import Candle, CandleInterval, FundingRate

from tribulnation.okx.core import present
from . import parse
from .mixin import OkxMarketBase, VenueMixin

BARS: Mapping[CandleInterval, Literal['1m', '5m', '15m', '1H', '4H', '1Dutc']] = {
  '1m': '1m',
  '5m': '5m',
  '15m': '15m',
  '1h': '1H',
  '4h': '4H',
  '1d': '1Dutc',
}
"""OKX's name of each interval. Its plain `1D` starts at UTC+8."""
MILLISECOND = timedelta(milliseconds=1)
"""The resolution of OKX's times. The bounds of candles and funding rates are exclusive:
widen by this much to include both ends."""
CANDLES_PAGE = 300
"""Candles per request, OKX's maximum."""
RECENT = timedelta(days=2)
"""How far back fills come from `fills`, which has 3 days. Older ones come from
`fills_history`, whose delay is not known."""
RECORD_DELAY = timedelta(minutes=1)
"""How long after a fill its record can be: OKX selects by the record's time."""
FUNDING_BILLS = '8'
"""The bill type of funding fees."""


def check_bounds(start: datetime | None, end: datetime | None):
  """Refuse a window without a timezone.

  Raises:
    ValueError: A bound is naive.
  """
  for bound in (start, end):
    if bound is not None and bound.utcoffset() is None:
      raise ValueError('History bounds must be timezone-aware')


async def candles(
  market: OkxMarketBase, interval: CandleInterval, start: datetime, end: datetime
) -> AsyncIterator[Sequence[Candle]]:
  """The candles opening within `[start, end)`, newest first."""
  if start == end:
    return
  pages = market.client.market.candles_history_paged(
    market.market_id,
    bar=BARS[interval],
    before=start - MILLISECOND,
    after=end + MILLISECOND,
    limit=CANDLES_PAGE,
  )
  async for page in pages.via(market.call_okx):
    rows = [parse.candle(row, market.instrument.size) for row in page]
    if kept := [row for row in rows if start <= row.time < end]:
      yield kept


async def funding_rates(
  market: OkxMarketBase, start: datetime | None, end: datetime | None
) -> AsyncIterator[Sequence[FundingRate]]:
  """The rates charged within `[start, end]`, newest first."""
  pages = market.client.public.funding_rate_history_paged(
    market.market_id,
    before=None if start is None else start - MILLISECOND,
    after=None if end is None else end + MILLISECOND,
  )
  async for page in pages.via(market.call_okx):
    kept = [
      FundingRate(
        rate=present(row['realizedRate'], row['instId'], 'realizedRate'),
        time=row['fundingTime'],
      )
      for row in page
      if (start is None or row['fundingTime'] >= start)
      and (end is None or row['fundingTime'] <= end)
    ]
    if kept:
      yield kept


async def funding_bills(
  venue: VenueMixin,
  inst_type: Literal['SWAP', 'FUTURES'],
  start: datetime,
  end: datetime,
  *,
  inst_id: str | None = None,
) -> AsyncIterator[Sequence[AccountBill]]:
  """The account's funding bills of linear contracts within `[start, end]`, newest first.

  Args:
    inst_id: One instrument, or all of the type.
  """
  pages = venue.client.account.bills_archive_paged(
    inst_type,
    inst_id=inst_id,
    ct_type='linear',
    type=FUNDING_BILLS,
    begin=start,
    end=end,
  )
  async for page in pages.via(venue.call_okx):
    if kept := [row for row in page if start <= row['ts'] <= end]:
      yield kept


async def own_fills(
  venue: VenueMixin,
  inst_type: Literal['SPOT', 'SWAP', 'FUTURES'],
  start: datetime,
  end: datetime,
  *,
  inst_id: str | None = None,
) -> AsyncIterator[Sequence[Fill]]:
  """The account's fills within `[start, end]`, newest first.

  Args:
    inst_id: One instrument, or all of the type.
  """
  split = datetime.now(timezone.utc) - RECENT
  until = end + RECORD_DELAY
  trade = venue.client.trade
  walks: list[PaginatedResponse[Fill, tuple[str | None, list[Fill]]]] = []
  if until >= split:
    walks.append(
      trade.fills_paged(inst_type, inst_id=inst_id, begin=max(start, split), end=until)
    )
  if start < split:
    walks.append(
      trade.fills_history_paged(
        inst_type, inst_id=inst_id, begin=start, end=min(until, split)
      )
    )
  seen: set[str] = set()
  for walk in walks:
    async for page in walk.via(venue.call_okx):
      fresh = [
        row
        for row in page
        if start <= row['fillTime'] <= end and row['billId'] not in seen
      ]
      seen.update(row['billId'] for row in fresh)
      if fresh:
        yield fresh
