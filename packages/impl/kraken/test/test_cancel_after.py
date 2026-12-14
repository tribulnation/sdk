"""`cancel_all_after` over Kraken Spot's account-wide `CancelAllOrdersAfter`."""

from unittest.mock import AsyncMock

import pytest
from typed_kraken import Kraken
from typed_kraken.spot.trading.cancel_all_orders_after import CancelAllOrdersAfter

from tribulnation.kraken.market.impl.mixin import Shared
from tribulnation.kraken.market.spot_market import SpotMarket
from tribulnation.sdk import BadRequest


def market() -> SpotMarket:
  """A Spot pair over a public client, without catalogue requests."""
  return SpotMarket(
    shared=Shared(client=Kraken.new(public=True)),
    meta={
      'pair': {'key': 'XXBTZUSD', 'symbol': 'BTC/USD', 'info': {'altname': 'XBTUSD'}}
    },  # type: ignore[typeddict-item]
  )


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
  """The typed `cancel_all_orders_after`, recording its calls."""
  mock = AsyncMock(return_value={})
  monkeypatch.setattr(CancelAllOrdersAfter, 'cancel_all_orders_after', mock)
  return mock


@pytest.mark.parametrize('seconds', [60, 60.0, 86399, 0])
async def test_timer_is_account_wide_in_whole_seconds(
  endpoint: AsyncMock, seconds: float
):
  """Whole seconds are sent as an integer; `0` disarms."""
  timer = await market().cancel_all_after(seconds)

  endpoint.assert_awaited_once_with(int(seconds))
  assert type(endpoint.await_args.args[0]) is int  # pyright: ignore[reportOptionalMemberAccess]
  assert timer.scope == 'account'
  assert (timer.min_seconds, timer.max_seconds) == (1, 86399)
  assert (timer.deadline is None) == (seconds == 0)


@pytest.mark.parametrize('seconds', [0.5, 30.5, 86400, -1])
async def test_out_of_range_or_fractional_seconds_are_refused(
  endpoint: AsyncMock, seconds: float
):
  """Kraken takes whole seconds under a day: anything else raises before sending."""
  with pytest.raises(BadRequest):
    await market().cancel_all_after(seconds)
  endpoint.assert_not_awaited()
