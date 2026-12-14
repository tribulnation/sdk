"""`cancel_all_after` over Binance USD-M's per-symbol `countdownCancelAll`."""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from typed_binance.usdm_futures.http.trading.countdown_cancel_all import (
  CountdownCancelAll,
)
from tribulnation.binance.market.impl.mixin import Shared
from tribulnation.binance.market.perp_market import PerpMarket
from tribulnation.binance.market.spot_market import SpotMarket
from tribulnation.sdk import NotSupported


@pytest.mark.parametrize(
  ('after', 'millis'),
  [
    (timedelta(seconds=30), 30000),
    (timedelta(milliseconds=250), 250),
    (timedelta(microseconds=100), 1),
    (timedelta(0), 0),
  ],
)
async def test_countdown_is_per_symbol_in_milliseconds(
  monkeypatch: pytest.MonkeyPatch, after: timedelta, millis: int
):
  """`after` becomes milliseconds for this symbol's countdown, a tiny one never `0`; zero disarms."""
  endpoint = AsyncMock(return_value={'symbol': 'BTCUSDT', 'countdownTime': millis})
  monkeypatch.setattr(CountdownCancelAll, 'countdown_cancel_all', endpoint)
  market = PerpMarket(shared=Shared.new(public=True), symbol='BTCUSDT')

  timer = await market.cancel_all_after(after)

  endpoint.assert_awaited_once_with('BTCUSDT', countdown_time=millis)
  assert timer.scope == 'market'
  assert (timer.deadline is None) == (not after)


async def test_spot_has_no_timer():
  """Binance spot has no countdown: the default `NotSupported`."""
  market = SpotMarket(shared=Shared.new(public=True), symbol='BTCUSDT')
  with pytest.raises(NotSupported):
    await market.cancel_all_after(timedelta(seconds=30))
