"""Candle windows: bounds, page edges, empty windows and retries."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typed_bitstamp import NetworkError as ClientNetworkError
from typed_bitstamp.market.ohlc import Candle as CandleRow

from tribulnation.bitstamp import BitstampMarket
from tribulnation.sdk import Context, NetworkError
from tribulnation.sdk.market import Candle, CandleInterval, candle_width

from .conftest import Fake

HOUR = timedelta(hours=1)
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def hourly(first: datetime, count: int) -> list[CandleRow]:
  """Made-up consecutive hourly rows."""
  price = Decimal(100)
  return [
    CandleRow(
      timestamp=first + i * HOUR,
      open=price,
      high=price,
      low=price,
      close=price,
      volume=Decimal(0),
    )
    for i in range(count)
  ]


def requested(fake: Fake) -> list[tuple[object, object]]:
  """The `limit` and `end` of every candle request."""
  return [
    (arguments['limit'], arguments['end'])
    for operation, arguments in fake.market.requests
    if operation == 'ohlc'
  ]


async def test_recorded_candles(venue: BitstampMarket, fake: Fake):
  """Rows keep Bitstamp's figures; requests take the symbol and the step in seconds."""
  first, last = fake.market.candles[0], fake.market.candles[-1]
  market = await venue.market('spot:BTC/USD')
  rows = await market.candles('1h', first['timestamp'], last['timestamp'] + HOUR)
  assert [c.time for c in rows] == [c['timestamp'] for c in fake.market.candles]
  assert rows[0] == Candle(
    time=datetime.fromtimestamp(1797544800, timezone.utc),
    open=Decimal('45929.15'),
    high=Decimal('45933.36'),
    low=Decimal('45506.34'),
    close=Decimal('45673.87'),
    volume=Decimal('80.57127435'),
  )
  operation, arguments = fake.market.requests[-1]
  assert operation == 'ohlc'
  assert (arguments['market_symbol'], arguments['step']) == ('btcusd', 3600)


@pytest.mark.parametrize('interval', ['1m', '5m', '15m', '1h', '4h', '1d'])
async def test_every_interval_asks_for_its_own_width(
  venue: BitstampMarket, fake: Fake, interval: CandleInterval
):
  """The step sent is as long as the interval."""
  market = await venue.market('spot:BTC/USD')
  width = candle_width(interval)
  await market.candles(interval, T0, T0 + width)
  assert fake.market.requests[-1][1]['step'] == width.total_seconds()


@pytest.mark.parametrize(
  'start,end,opens,limit,last',
  [
    # Both on the grid: the candle opening at `end` is left out.
    (T0, T0 + 3 * HOUR, [0, 1, 2], 3, T0 + 3 * HOUR - timedelta(seconds=1)),
    # Inside a candle: the one containing `start` opened before it.
    (T0 + HOUR / 2, T0 + 3 * HOUR, [1, 2], 3, T0 + 3 * HOUR - timedelta(seconds=1)),
    # Just after an open: that candle still counts.
    (T0, T0 + HOUR + timedelta(milliseconds=500), [0, 1], 2, T0 + HOUR),
    # Between two opens.
    (
      T0 + HOUR / 4,
      T0 + HOUR / 2,
      [],
      1,
      T0 + HOUR / 2 - timedelta(seconds=1),
    ),
  ],
)
async def test_bounds(
  venue: BitstampMarket,
  fake: Fake,
  start: datetime,
  end: datetime,
  opens: list[int],
  limit: int,
  last: datetime,
):
  """`start` is inclusive and `end` exclusive, on the grid or off it."""
  fake.market.candles = hourly(T0 - 5 * HOUR, 20)
  market = await venue.market('spot:BTC/USD')
  assert [c.time for c in await market.candles('1h', start, end)] == [
    T0 + i * HOUR for i in opens
  ]
  assert requested(fake) == [(limit, last)]


async def test_equal_bounds_request_nothing(venue: BitstampMarket, fake: Fake):
  """An empty range has no candles."""
  market = await venue.market('spot:BTC/USD')
  assert await market.candles('1h', T0, T0) == []
  assert requested(fake) == []


@pytest.mark.parametrize('offset', [timedelta(0), HOUR / 2])
async def test_page_edges(venue: BitstampMarket, fake: Fake, offset: timedelta):
  """No candle is lost or repeated between pages, also from an unaligned start."""
  fake.market.candles = hourly(T0 - 10 * HOUR, 2100)
  market = await venue.market('perp:BTC/USD-PERP')
  pages = [
    [c.time for c in page]
    async for page in market.candles('1h', T0 + offset, T0 + 2001 * HOUR)
  ]
  skipped = 1 if offset else 0
  assert [len(page) for page in pages] == [1000 - skipped, 1000, 1]
  assert [t for page in pages for t in page] == [
    T0 + i * HOUR for i in range(skipped, 2001)
  ]


async def test_end_in_the_future(venue: BitstampMarket, fake: Fake):
  """Candles that do not exist yet count towards a request, but none is lost."""
  fake.market.candles = hourly(T0, 5)
  market = await venue.market('spot:BTC/USD')
  rows = await market.candles('1h', T0, T0 + 2500 * HOUR)
  assert [c.time for c in rows] == [T0 + i * HOUR for i in range(5)]


async def test_empty_windows_do_not_end_the_walk(venue: BitstampMarket, fake: Fake):
  """The walk goes on past windows without candles, and yields no empty page."""
  fake.market.candles = hourly(T0, 2) + hourly(T0 + 2000 * HOUR, 2)
  market = await venue.market('spot:BTC/USD')
  pages = [page async for page in market.candles('1h', T0, T0 + 2002 * HOUR)]
  assert [[c.time for c in page] for page in pages] == [
    [T0, T0 + HOUR],
    [T0 + 2000 * HOUR, T0 + 2001 * HOUR],
  ]
  assert len(requested(fake)) == 3


async def test_a_failed_page_is_retried_alone(venue: BitstampMarket, fake: Fake):
  """A retry repeats the failed request only, with the same window."""
  fake.market.candles = hourly(T0, 2500)
  market = await venue.market('spot:BTC/USD')
  fake.market.errors = [None, ClientNetworkError('dropped')]
  with Context().retried(NetworkError, max_retries=1, base_delay=0).use():
    rows = await market.candles('1h', T0, T0 + 2500 * HOUR)
  assert [c.time for c in rows] == [T0 + i * HOUR for i in range(2500)]
  second = timedelta(seconds=1)
  assert requested(fake) == [
    (1000, T0 + 1000 * HOUR - second),
    (1000, T0 + 2000 * HOUR - second),
    (1000, T0 + 2000 * HOUR - second),
    (500, T0 + 2500 * HOUR - second),
  ]
