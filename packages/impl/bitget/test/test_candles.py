"""Bitget candle windows obey SDK bounds without sorting or buffering history."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from typed_bitget import Bitget
from typed_bitget.classic.mix.market.candles.history import History
from typed_bitget.classic.spot.candles import Candles
from typed_bitget.schemas import MixCandle
from typed_core.exceptions import BadRequest

from tribulnation.sdk.market import CandleInterval
from tribulnation.bitget.market import PerpMarket, SpotMarket
from tribulnation.bitget.core import SdkMixin
from tribulnation.bitget.market.impl.candles import SpotCandle

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)


@dataclass
class Harness:
  """A real market and typed pager with only its HTTP endpoint replaced."""

  market: SpotMarket | PerpMarket
  request: AsyncMock
  window: int
  spot: bool

  def row(
    self, index: int, *, width: timedelta = MINUTE, offset: timedelta = timedelta(0)
  ) -> SpotCandle | MixCandle:
    """Build one parsed venue row at a known opening time."""
    values: MixCandle = (
      START + offset + index * width,
      Decimal(1),
      Decimal(2),
      Decimal(1),
      Decimal(2),
      Decimal(3),
      Decimal(4),
    )
    return (*values, Decimal(5)) if self.spot else values


@pytest.fixture(params=['spot', 'usdt', 'usdc'])
def harness(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
  """Exercise both endpoint families through their generated pagination."""
  endpoint = AsyncMock()
  account = SdkMixin(client=Bitget.new(public=True))
  if request.param == 'spot':
    monkeypatch.setattr(Candles, 'candles', endpoint)
    return Harness(SpotMarket(account=account, symbol='BTCUSDT'), endpoint, 999, True)
  monkeypatch.setattr(History, 'history', endpoint)
  from tribulnation.bitget.market.impl.parse import PERP_PRODUCTS

  product = PERP_PRODUCTS[request.param]
  symbol = {'usdt': 'BTCUSDT', 'usdc': 'BTCPERP'}[request.param]
  return Harness(
    PerpMarket(account=account, symbol=symbol, perp_product=product),
    endpoint,
    198,
    False,
  )


async def test_half_open_windows_preserve_native_order(harness: Harness):
  """A shared boundary belongs to the next window and end is excluded."""
  n = harness.window
  harness.request.side_effect = [
    [harness.row(n), harness.row(n - 1), harness.row(0)],
    [harness.row(n + 2), harness.row(n + 1), harness.row(n), harness.row(n - 1)],
  ]
  pages = [
    page async for page in harness.market.candles('1m', START, START + (n + 2) * MINUTE)
  ]
  assert [[c.time for c in page] for page in pages] == [
    [START + (n - 1) * MINUTE, START],
    [START + (n + 1) * MINUTE, START + n * MINUTE],
  ]
  assert harness.request.await_count == 2
  if isinstance(harness.market, PerpMarket):
    assert all(
      call.kwargs['product_type'] == harness.market.product
      for call in harness.request.await_args_list
    )


async def test_trading_is_unimplemented_offline(harness: Harness):
  """Check the deliberate trading gap on USDC futures using a fixture client, never a
  live account. Spot (`test_spot_trading.py`) and USDT futures
  (`test_perp_trading.py`) trade."""
  if harness.market.product != 'USDC-FUTURES':
    pytest.skip('spot and USDT futures trade on a UTA account')
  gap = 'Trading is not implemented'
  with pytest.raises(NotImplementedError, match=gap):
    await harness.market.place_order(
      {'type': 'LIMIT', 'qty': Decimal(1), 'price': Decimal(1)}
    )
  with pytest.raises(NotImplementedError, match=gap):
    await harness.market.cancel_order('fixture-order')
  harness.request.assert_not_called()


async def test_fractional_bounds_keep_only_matching_opens(harness: Harness):
  """Wire timestamp rounding must not drop an opening before a fractional end."""
  harness.request.return_value = [harness.row(2), harness.row(1), harness.row(0)]
  start = START + timedelta(microseconds=1)
  end = START + MINUTE + timedelta(microseconds=1)
  assert [c.time for c in await harness.market.candles('1m', start, end)] == [
    START + MINUTE
  ]
  call = harness.request.await_args
  assert call is not None
  assert call.kwargs['end_time'] > end


async def test_empty_window_does_not_hide_later_data(harness: Harness):
  """An empty historical interval does not terminate the complete range."""
  n = harness.window
  harness.request.side_effect = [[], [harness.row(n)]]
  assert [
    c.time for c in await harness.market.candles('1m', START, START + (n + 1) * MINUTE)
  ] == [START + n * MINUTE]
  assert harness.request.await_count == 2


async def test_first_page_does_not_fetch_later_windows(harness: Harness):
  """Iteration streams one bounded page without reading the whole request."""
  harness.request.return_value = [harness.row(0)]
  pages = harness.market.candles('1m', START, START + 3 * harness.window * MINUTE)
  async for page in pages:
    assert [c.time for c in page] == [START]
    break
  assert harness.request.await_count == 1


async def test_daily_candles_open_at_midnight_utc(harness: Harness):
  """Bitget's plain daily interval opens at 16:00 UTC, only its `utc` one at 00:00."""

  async def answer(*_: object, granularity: str, **__: object):
    """Answer three days on the grid that `granularity` names."""
    offset = timedelta(0) if granularity.endswith('utc') else timedelta(hours=-8)
    return [harness.row(i, width=DAY, offset=offset) for i in range(3)]

  harness.request.side_effect = answer
  rows = await harness.market.candles('1d', START, START + 3 * DAY)
  assert [c.time for c in rows] == [START + i * DAY for i in range(3)]


async def test_a_year_of_daily_candles(harness: Harness):
  """A year takes several requests: Bitget refuses one of 91 days on futures, and answers
  only the newest 300 days of one on spot."""

  async def answer(*_: object, start_time: datetime, end_time: datetime, **__: object):
    """Answer the days asked for, or refuse the range as Bitget does."""
    if not harness.spot and end_time - start_time >= 91 * DAY:
      raise BadRequest('40017', 'Parameter verification failed startTime || endTime')
    days = [harness.row(i, width=DAY) for i in range(365)]
    return [row for row in days if start_time <= row[0] <= end_time][-300:]

  harness.request.side_effect = answer
  rows = await harness.market.candles('1d', START, START + 365 * DAY)
  assert [c.time for c in rows] == [START + i * DAY for i in range(365)]


@pytest.mark.parametrize(
  ('interval', 'width', 'reach'),
  [
    ('1h', timedelta(hours=1), 60 * DAY),
    ('4h', timedelta(hours=4), 240 * DAY),
    ('1d', DAY, 1440 * DAY),
  ],
)
async def test_spot_start_before_the_kept_history(
  monkeypatch: pytest.MonkeyPatch,
  interval: CandleInterval,
  width: timedelta,
  reach: timedelta,
):
  """Bitget leaves out candles it has when a request starts before those it keeps, by its
  own clock, here half a minute ahead."""
  market = SpotMarket(
    account=SdkMixin(client=Bitget.new(public=True)), symbol='BTCUSDT'
  )
  harness = Harness(market, AsyncMock(), 999, True)
  now = datetime.now(timezone.utc)
  count = reach // width
  offset = now.replace(hour=0, minute=0, second=0, microsecond=0) - START
  kept = [harness.row(-i, width=width, offset=offset) for i in range(1, count)]
  kept = [row for row in kept if row[0] >= now - reach + 2 * MINUTE]

  async def answer(
    *_: object, start_time: datetime, end_time: datetime, **__: object
  ) -> list[SpotCandle | MixCandle]:
    """Answer the rows in range, or none when the range starts too early."""
    if start_time < now - reach + MINUTE / 2:
      return []
    return [row for row in kept if start_time <= row[0] <= end_time]

  harness.request.side_effect = answer
  monkeypatch.setattr(Candles, 'candles', harness.request)
  rows = await market.candles(interval, now - 2 * reach, now)
  assert sorted(c.time for c in rows) == sorted(row[0] for row in kept)
  harness.request.reset_mock()
  assert await market.candles(interval, now - 3 * reach, now - 2 * reach) == []
  harness.request.assert_not_awaited()


async def test_empty_range_needs_no_request(harness: Harness):
  """Equal bounds produce an empty response without touching the venue."""
  assert await harness.market.candles('1m', START, START) == []
  harness.request.assert_not_awaited()


def test_invalid_bounds_fail_before_request(harness: Harness):
  """Both required bounds must be aware and ordered."""
  with pytest.raises(ValueError, match='timezone-aware'):
    harness.market.candles('1m', START.replace(tzinfo=None), START)
  with pytest.raises(ValueError, match='precede'):
    harness.market.candles('1m', START + MINUTE, START)
  harness.request.assert_not_awaited()


async def test_full_perp_window_does_not_walk_before_start(
  monkeypatch: pytest.MonkeyPatch,
):
  """Two wire-boundary rows can fill the cap without requiring another request."""
  harness = Harness(
    PerpMarket(account=SdkMixin(client=Bitget.new(public=True)), symbol='BTCUSDT'),
    AsyncMock(),
    198,
    False,
  )
  harness.request.side_effect = [
    [harness.row(index) for index in range(-1, 199)],
    AssertionError('A complete bounded window must not page backwards'),
  ]
  monkeypatch.setattr(History, 'history', harness.request)
  rows = await harness.market.candles('1m', START, START + 198 * MINUTE)
  assert [c.time for c in rows] == [START + i * MINUTE for i in range(198)]
  harness.request.assert_awaited_once()
