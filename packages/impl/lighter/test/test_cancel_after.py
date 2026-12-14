"""`cancel_all_after` over Lighter's account-wide scheduled cancel-all (`L2CancelAllOrders`)."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing_extensions import Any, cast

import pytest
from typed_lighter import Lighter

from tribulnation.lighter.core import Shared
from tribulnation.lighter.market.markets import LighterPerpMarket, LighterSpotMarket
from tribulnation.sdk import AuthError, BadRequest, NotSupported


@dataclass
class Tx:
  """Record cancel-all requests instead of signing them."""

  cancels: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

  async def cancel_all_orders(self, cancel: dict[str, Any]) -> dict[str, Any]:
    """Record the request; answer an acceptance."""
    self.cancels.append(cancel)
    return {'code': 200, 'tx_hash': 'ab'}


@dataclass
class Client:
  """The client attributes `cancel_all_after` reaches."""

  tx: Tx = field(default_factory=Tx)
  account_signer: object | None = field(default_factory=object)
  """Any signer: trading checks one is configured."""


def perp(client: Client) -> LighterPerpMarket:
  """Perpetual market 1 over `client`."""
  return LighterPerpMarket(shared=Shared(client=cast(Lighter, client)), market_index=1)


async def test_schedules_the_account_cancel_all():
  """The schedule's `cancel_at` is the deadline `after` from now."""
  client = Client()

  before = datetime.now(timezone.utc)
  timer = await perp(client).cancel_all_after(timedelta(seconds=330))

  assert timer.scope == 'account' and timer.min_after == timedelta(seconds=301)
  assert timer.deadline is not None
  assert timedelta(seconds=330) <= timer.deadline - before < timedelta(seconds=331)
  assert client.tx.cancels == [{'mode': 'scheduled', 'cancel_at': timer.deadline}]


async def test_zero_aborts_the_schedule():
  """Zero aborts the scheduled cancel-all."""
  client = Client()

  timer = await perp(client).cancel_all_after(timedelta(0))

  assert timer.deadline is None
  assert client.tx.cancels == [{'mode': 'abort'}]


@pytest.mark.parametrize('seconds', [60, 300, -1])
async def test_under_five_minutes_is_refused_not_clamped(seconds: float):
  """Lighter schedules at least 300 s ahead on arrival: 300 or closer raises, and nothing is sent."""
  client = Client()

  with pytest.raises(BadRequest):
    await perp(client).cancel_all_after(timedelta(seconds=seconds))
  assert client.tx.cancels == []


async def test_needs_an_api_key():
  """Without an API key the schedule can't be signed: an `AuthError`, nothing sent."""
  client = Client(account_signer=None)

  with pytest.raises(AuthError):
    await perp(client).cancel_all_after(timedelta(seconds=330))
  assert client.tx.cancels == []


async def test_spot_has_no_timer():
  """Spot markets keep the default `NotSupported`."""
  market = LighterSpotMarket(
    shared=Shared(client=cast(Lighter, Client())),
    market_index=2048,
    base_asset=1,
    quote_asset=3,
  )
  with pytest.raises(NotSupported):
    await market.cancel_all_after(timedelta(seconds=330))
