"""The account's fills and funding. Each page is one request that a caller's retries repeat
alone."""

from datetime import datetime, timedelta, timezone

from typing_extensions import AsyncIterable, AsyncIterator, Sequence
from tribulnation.sdk.market import ExchangeFundingPayment, FundingRate

from tribulnation.gate.core import Mixin, present
from . import parse

SECOND = timedelta(seconds=1)
"""The resolution of Gate's bounds. The client drops their fraction, and Gate does not say
whether it includes `to`: ask for one second more."""
SPOT_WINDOW = timedelta(days=30)
"""The longest range of fills on pairs that Gate takes in one request."""
PAGE = 1000
"""Rows per request, the most that Gate documents."""


def utc(bound: datetime) -> datetime:
  """A bound in UTC: in a zone with summer time, a day more or less can be 23 or 25 hours.

  Raises:
    ValueError: It has no timezone.
  """
  if bound.utcoffset() is None:
    raise ValueError('History bounds must be timezone-aware')
  return bound.astimezone(timezone.utc)


async def spot_pages(
  venue: Mixin, start: datetime, end: datetime, *, pair: str | None
) -> AsyncIterator[Sequence[parse.Fill]]:
  """What Gate sends for a window, latest part first. The parts share one second. Gate
  refuses the pages of one part after 101,000 fills."""
  upper = end + SECOND
  while upper > start:
    lower = max(start, upper - SPOT_WINDOW)
    pages = venue.client.spot.my_trades_paged(
      currency_pair=pair, from_=lower, to=upper, limit=PAGE
    )
    async for page in pages.via(venue.call_gate):
      yield [parse.spot_fill(row) for row in page]
    upper = lower


async def perp_pages(
  venue: Mixin, start: datetime, end: datetime, *, contract: str | None
) -> AsyncIterator[Sequence[parse.Fill]]:
  """What Gate sends for a window."""
  pages = venue.client.futures.my_trades_timerange_paged(
    'usdt', contract=contract, from_=start, to=end + SECOND, limit=PAGE
  )
  async for page in pages.via(venue.call_gate):
    yield [
      parse.perp_fill(row, id=row.get('trade_id'), time=row.get('create_time'))
      for row in page
    ]


async def within(
  pages: AsyncIterable[Sequence[parse.Fill]], start: datetime, end: datetime
) -> AsyncIterator[Sequence[parse.Fill]]:
  """The fills within `[start, end]`, each once: pages move when a fill is added."""
  seen: set[tuple[str, str | None, str | None]] = set()
  async for page in pages:
    fresh: list[parse.Fill] = []
    for fill in page:
      if start <= fill.time <= end and fill.key not in seen:
        seen.add(fill.key)
        fresh.append(fill)
    if fresh:
      yield fresh


async def funding(
  venue: Mixin, start: datetime, end: datetime, *, contract: str | None
) -> AsyncIterator[Sequence[ExchangeFundingPayment]]:
  """The account's funding within `[start, end]`, on one contract or on all.

  Raises:
    MissingData: Gate leaves out a field, such as the contract before 2023-10-30.
  """
  pages = venue.client.futures.account_book_paged(
    'usdt', contract=contract, type='fund', from_=start, to=end + SECOND, limit=PAGE
  )
  seen: set[str] = set()
  async for page in pages.via(venue.call_gate):
    fresh: list[ExchangeFundingPayment] = []
    for row in page:
      market_id = present(
        row.get('contract') or contract, 'a funding payment', 'contract'
      )
      id = present(row.get('id'), market_id, 'id')
      time = present(row.get('time'), market_id, 'time')
      if start <= time <= end and id not in seen:
        seen.add(id)
        amount = present(row.get('change'), market_id, 'change')
        fresh.append(
          ExchangeFundingPayment(amount=amount, time=time, market_id=market_id)
        )
    if fresh:
      yield fresh


async def funding_rates(
  venue: Mixin, start: datetime | None, end: datetime | None, *, contract: str
) -> AsyncIterator[Sequence[FundingRate]]:
  """The rates back from `end` until `start`, which is not sent: Gate refuses one older than
  180 days, and serves the same rates without it. Its own end is exclusive here."""
  to = None if end is None else end + SECOND
  pages = venue.client.futures.funding_rate_history_paged(
    contract, settle='usdt', to=to
  )
  async for page in pages.via(venue.call_gate):
    kept = [row for row in page if start is None or row['t'] >= start]
    if kept:
      yield [FundingRate(rate=row['r'], time=row['t']) for row in kept]
    if len(kept) < len(page):
      break
