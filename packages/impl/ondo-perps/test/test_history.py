"""Candles and funding rates across pages."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from tribulnation.ondo_perps import OndoPerpsMarket
from tribulnation.sdk.market import CandleInterval

from .conftest import Fake, hours

PERP = 'perp:BTC-USD.P'
START = datetime(2026, 12, 1, 0, 0, 25, tzinfo=timezone.utc)


async def test_candles_across_requests(public: OndoPerpsMarket, fake: Fake):
  """Every open in `[start, end)` once, without an API key, though the venue adds the
  one that `start` falls in."""
  end = START.replace(second=0) + timedelta(minutes=12_000)
  candles = (await public.market(PERP)).candles('1m', START, end)
  found = await candles
  times = [c.time for c in found]
  first = START.replace(second=0) + timedelta(minutes=1)
  assert times == [first + timedelta(minutes=i) for i in range(11_999)]
  bar = found[0]
  assert (bar.open, bar.high, bar.low, bar.close) == (
    1,
    Decimal('4.1'),
    Decimal('0.5'),
    2,
  )
  assert bar.volume == 10
  asked = [q['symbol'] for q in fake.asked('/v1/perps/history')]
  assert asked == ['BTCUSD.P'] * 3


async def test_candles_that_have_not_opened_are_left_out(public: OndoPerpsMarket):
  """The venue sends them when `end` is ahead. The one still forming stays."""
  now = datetime.now(timezone.utc)
  market = await public.market(PERP)
  day = timedelta(days=1)
  found = await market.candles('1d', now - 2 * day, now + 3 * day)
  assert found[0].time.date() == (now - day).date()
  assert now - day < found[-1].time <= datetime.now(timezone.utc)
  assert await market.candles('1d', now + day, now + 3 * day) == []


async def test_a_candle_opening_just_before_the_end(public: OndoPerpsMarket):
  """Kept, though the venue takes `to` in whole seconds. One opening at `end` is not."""
  first, hour = START.replace(second=0), timedelta(hours=1)
  candles = (await public.market(PERP)).candles
  found = await candles('1h', first, first + hour + timedelta(microseconds=1))
  assert [c.time for c in found] == [first, first + hour]
  found = await candles('1h', first, first + hour)
  assert [c.time for c in found] == [first]


async def test_a_disabled_market_has_no_candles(public: OndoPerpsMarket, fake: Fake):
  """The venue answers with empty lists."""
  [_, bnb, _] = fake.replies['/v1/markets']['result']['perps']['tradingPairs']
  bnb['disabled'] = True
  market = await public.market('perp:BNB-USD.P')
  assert await market.candles('1h', START, START + timedelta(hours=5)) == []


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
  assert [q['resolution'] for q in fake.asked('/v1/perps/history')] == [resolution]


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
