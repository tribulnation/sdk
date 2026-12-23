"""The next funding, and the history of charges: bounds, pages and Bitstamp's errors."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typed_bitstamp import ApiError as ClientApiError
from typed_bitstamp.market.funding_rate_history import HistoricalFundingRate

from tribulnation.bitstamp import BitstampMarket
from tribulnation.sdk import ApiError
from tribulnation.sdk.market import FundingRate, NextFunding

from .conftest import Fake

PERP = 'perp:BTC/USD-PERP'
T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)
INTERVAL = timedelta(hours=8)


@pytest.fixture
def charges(fake: Fake) -> list[FundingRate]:
  """250 made-up charges, each with its own rate, newest first."""
  fake.market.charges = [
    HistoricalFundingRate(timestamp=T0 + i * INTERVAL, funding_rate=Decimal(i))
    for i in range(250)
  ]
  return [FundingRate(rate=Decimal(i), time=T0 + i * INTERVAL) for i in range(250)][
    ::-1
  ]


async def test_next_funding_keeps_bitstamps_time(venue: BitstampMarket, fake: Fake):
  """The time is not derived from the interval: closed markets skip charges."""
  market = await venue.perp_market(PERP)
  expected = NextFunding(
    rate=fake.market.funding['funding_rate'],
    time=datetime(2026, 12, 24, 8, tzinfo=timezone.utc),
    interval=INTERVAL,
  )
  minute = timedelta(minutes=1)
  other = await venue.perp_market('perp:EUR/USD-PERP')
  assert await market.next_funding(ttl=minute) == expected
  assert await market.next_funding(ttl=minute) == expected
  await other.next_funding(ttl=minute)
  assert fake.market.requests[1:] == [
    ('funding_rate', {'market_symbol': 'btcusd-perp'}),
    ('funding_rate', {'market_symbol': 'eurusd-perp'}),
  ]


async def test_every_charge_is_served_once(
  venue: BitstampMarket, fake: Fake, charges: list[FundingRate]
):
  """Without bounds the walk goes back to the first charge."""
  assert await (await venue.perp_market(PERP)).funding_rates() == charges
  request = ('funding_rate_history', {'market_symbol': 'btcusd-perp'})
  assert fake.market.requests[1:] == [request] * 3


@pytest.mark.parametrize(
  'start,end,first,last',
  [
    # Both bounds are inclusive.
    (T0 + 10 * INTERVAL, T0 + 12 * INTERVAL, 10, 12),
    # Requests take whole seconds, which must not let an earlier charge in.
    (T0 + 10 * INTERVAL + timedelta(milliseconds=1), T0 + 12 * INTERVAL, 11, 12),
    # Exactly one full page, and one more than that.
    (T0 + 10 * INTERVAL, T0 + 109 * INTERVAL, 10, 109),
    (T0 + 10 * INTERVAL, T0 + 110 * INTERVAL, 10, 110),
  ],
)
async def test_bounds(
  venue: BitstampMarket,
  charges: list[FundingRate],
  start: datetime,
  end: datetime,
  first: int,
  last: int,
):
  """The charges in the range, and no others."""
  rates = await (await venue.perp_market(PERP)).funding_rates(start, end)
  assert [r.rate for r in rates] == list(range(last, first - 1, -1))


async def test_a_range_without_charges_is_empty(
  venue: BitstampMarket, charges: list[FundingRate]
):
  """Bitstamp answers it with an error."""
  market = await venue.perp_market(PERP)
  start = T0 + timedelta(hours=1)
  assert await market.funding_rates(start, start + timedelta(hours=1)) == []


@pytest.mark.parametrize(
  'error',
  [
    ClientApiError(400, '<html>'),
    ClientApiError(400, {'message': 'Bad request'}),
    ClientApiError(
      502, {'message': 'Cannot fetch funding rate history for market BTC/USD-PERP'}
    ),
  ],
)
async def test_other_errors_are_not_hidden(
  venue: BitstampMarket, fake: Fake, error: ClientApiError
):
  """Only that status and message mean an empty range."""
  market = await venue.perp_market(PERP)
  fake.market.errors = [error]
  with pytest.raises(ApiError):
    await market.funding_rates(T0, T0 + INTERVAL)
