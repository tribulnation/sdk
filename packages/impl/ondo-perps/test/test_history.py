"""Candles and funding rates across pages."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from tribulnation.ondo_perps import OndoPerpsMarket
from tribulnation.sdk.market import CandleInterval

from .conftest import Fake, hours

PERP = 'perp:BTC-USD.P'
START = datetime(2026, 12, 1, 0, 0, 25, tzinfo=timezone.utc)


@pytest.mark.parametrize('market,path', [(PERP, 'perps'), ('spot:SPY-USDC', 'spot')])
async def test_candles_across_requests(
  venue: OndoPerpsMarket, fake: Fake, market: str, path: str
):
  """Every open in `[start, end)` once, though the venue adds one at each end."""
  end = START.replace(second=0) + timedelta(minutes=12_000)
  candles = (await venue.market(market)).candles('1m', START, end)
  found = await candles
  times = [c.time for c in found]
  first = START.replace(second=0) + timedelta(minutes=1)
  assert times == [first + timedelta(minutes=i) for i in range(11_999)]
  bar = found[0]
  assert (bar.open, bar.high, bar.low, bar.close) == (1, 4, Decimal('0.5'), 2)
  assert bar.volume == 10
  asked = [q['market'] for q in fake.asked(f'/v1/{path}/candles')]
  assert asked == [market.partition(':')[2]] * 3


@pytest.mark.parametrize(
  'interval,resolution,width',
  [
    ('1m', '1', timedelta(minutes=1)),
    ('5m', '5', timedelta(minutes=5)),
    ('15m', '15', timedelta(minutes=15)),
    ('1h', '60', timedelta(hours=1)),
    ('4h', '240', timedelta(hours=4)),
    ('1d', '1D', timedelta(days=1)),
  ],
)
async def test_candle_intervals(
  venue: OndoPerpsMarket,
  fake: Fake,
  interval: CandleInterval,
  resolution: str,
  width: timedelta,
):
  """Each interval under the venue's name."""
  market = await venue.market(PERP)
  candles = await market.candles(interval, START, START + 3 * width)
  assert candles[1].time - candles[0].time == width
  assert [q['resolution'] for q in fake.asked('/v1/perps/candles')] == [resolution]


async def test_funding_rates_across_pages(venue: OndoPerpsMarket, fake: Fake):
  """Every rate once, newest first."""
  fake.paid = hours(2500, last=START)
  market = await venue.perp.market('BTC-USD.P')
  rates = await market.funding_rates()
  assert [r.time for r in rates] == fake.paid
  assert rates[0].rate == Decimal('0.0000063')
  assert len(fake.asked('/v1/perps/funding_rate_history')) == 3


async def test_funding_rate_bounds_are_inclusive(venue: OndoPerpsMarket, fake: Fake):
  """Rates paid exactly at a bound are kept, those outside dropped."""
  fake.paid = hours(10, last=START)
  market = await venue.perp.market('BTC-USD.P')
  rates = await market.funding_rates(fake.paid[6], fake.paid[2])
  assert [r.time for r in rates] == fake.paid[2:7]
  (asked,) = fake.asked('/v1/perps/funding_rate_history')
  first, last = (int(t.timestamp() * 1000) for t in (fake.paid[6], fake.paid[2]))
  # Ondo Perps leaves out a rate paid exactly at `endTime`.
  assert (int(asked['startTime']), int(asked['endTime'])) == (first, last + 1)
