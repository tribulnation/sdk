"""`cancel_all_after` over Aster's per-symbol `countdownCancelAll`."""

from unittest.mock import AsyncMock

import pytest
from typed_aster.futures.trade.countdown_cancel_all import CountdownCancelAllEndpoint
from tribulnation.aster import AsterMarket
from tribulnation.aster.market.markets import PerpMarket, SpotMarket
from tribulnation.sdk import BadRequest, NotSupported


def perp() -> PerpMarket:
  """A testnet perpetual over a public client, without catalogue requests."""
  return PerpMarket(
    shared=AsterMarket.new(public=True, mainnet=False).shared, symbol='ASTERUSDT'
  )


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
  """The typed `countdown_cancel_all`, recording its calls."""
  mock = AsyncMock(return_value={'symbol': 'ASTERUSDT', 'countdownTime': 0})
  monkeypatch.setattr(CountdownCancelAllEndpoint, 'countdown_cancel_all', mock)
  return mock


@pytest.mark.parametrize(
  ('seconds', 'millis'), [(30, 30000), (2.5, 2500), (0.0001, 1), (0, 0)]
)
async def test_countdown_is_per_symbol_in_milliseconds(
  endpoint: AsyncMock, seconds: float, millis: int
):
  """Seconds become milliseconds, a tiny timer never rounds to `0`, and `0` disarms."""
  timer = await perp().cancel_all_after(seconds)

  endpoint.assert_awaited_once_with('ASTERUSDT', countdown_time=millis)
  assert timer.scope == 'market'
  assert (timer.deadline is None) == (seconds == 0)


async def test_negative_seconds_are_refused_before_sending(endpoint: AsyncMock):
  """A negative timer raises `BadRequest` and sends nothing."""
  with pytest.raises(BadRequest):
    await perp().cancel_all_after(-1)
  endpoint.assert_not_awaited()


async def test_spot_has_no_timer():
  """Aster spot has no countdown: the default `NotSupported`."""
  spot = SpotMarket(
    shared=AsterMarket.new(public=True, mainnet=False).shared, symbol='ASTERUSDT'
  )
  with pytest.raises(NotSupported):
    await spot.cancel_all_after(30)
