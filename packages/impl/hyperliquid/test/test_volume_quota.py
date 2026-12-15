"""`volume_quota` from `userRateLimit`: the account's `/exchange` request budget."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typing_extensions import Any, cast
from typed_hyperliquid import Hyperliquid, core

from tribulnation.hyperliquid.market.impl.mixin import Shared
from tribulnation.hyperliquid.market.perps_exchange import PerpExchange
from tribulnation.hyperliquid.market.spot_exchange import SpotExchange
from tribulnation.sdk import NetworkError
from tribulnation.sdk.market import VolumeQuota

ADDRESS = '0xabc'
SECOND = timedelta(seconds=1)


@dataclass
class Info:
  """Answer `userRateLimit` from `limit`, recording the user of each request."""

  limit: dict[str, Any] = field(
    default_factory=lambda: {
      'cumVlm': Decimal('2345.123456789'),
      'nRequestsUsed': 1945,
      'nRequestsCap': 12345,
      'nRequestsSurplus': 0,
    }
  )
  users: list[str] = field(default_factory=list[str])
  error: Exception | None = None

  async def user_rate_limit(self, *, user: str) -> dict[str, Any]:
    """Record the request; answer `limit` or raise `error`."""
    self.users.append(user)
    if self.error is not None:
      raise self.error
    return dict(self.limit)


@dataclass
class Client:
  """The client attributes the read reaches."""

  info: Info = field(default_factory=Info)


def shared(info: Info, *, address: str | None = ADDRESS) -> Shared:
  """The account at `address` over a fake client."""
  return Shared(client=cast(Hyperliquid, Client(info=info)), maybe_address=address)


def perp(s: Shared) -> PerpExchange:
  """The default perpetual dex of `s`."""
  return PerpExchange(shared=s, dex=None)


async def test_maps_the_request_budget():
  """`remaining` is cap plus surplus less used; the account's address is asked."""
  info = Info()
  before = datetime.now(timezone.utc)

  quota = await perp(shared(info)).volume_quota()

  assert quota == VolumeQuota(
    remaining=10400,
    observed_at=quota.observed_at,
    cap=12345,
    used=1945,
    volume=Decimal('2345.123456789'),
  )
  assert before <= quota.observed_at <= datetime.now(timezone.utc)
  assert info.users == [ADDRESS]


async def test_surplus_adds_to_the_cap():
  """Unused reserved requests carried over count as remaining."""
  info = Info()
  info.limit.update(nRequestsUsed=0, nRequestsCap=10000, nRequestsSurplus=500)

  quota = await perp(shared(info)).volume_quota()

  assert (quota.remaining, quota.cap, quota.used) == (10500, 10000, 0)


async def test_an_overspent_budget_has_nothing_remaining():
  """Past its cap the account is throttled: zero remains, never a negative count."""
  info = Info()
  info.limit.update(nRequestsUsed=12000, nRequestsCap=10000, nRequestsSurplus=0)

  quota = await perp(shared(info)).volume_quota()

  assert quota.remaining == 0 and quota.used == 12000


async def test_exchanges_share_one_read_within_ttl():
  """Perpetual and spot exchanges of one address share an answer younger than `ttl`."""
  info = Info()
  s = shared(info)

  first = await perp(s).volume_quota(ttl=60 * SECOND)
  second = await SpotExchange(shared=s).volume_quota(ttl=60 * SECOND)

  assert first == second and info.users == [ADDRESS]


async def test_no_ttl_asks_afresh():
  """`ttl=None` sends a request every time."""
  info = Info()
  s = shared(info)

  await perp(s).volume_quota(ttl=60 * SECOND)
  await perp(s).volume_quota()

  assert info.users == [ADDRESS, ADDRESS]


async def test_a_failed_read_raises_an_sdk_error():
  """A transport failure is translated and raised; it never answers `None`."""
  info = Info(error=core.NetworkError('reset'))

  with pytest.raises(NetworkError):
    await perp(shared(info)).volume_quota()


async def test_needs_an_address():
  """Without an address there is no account to read."""
  with pytest.raises(ValueError, match='Address'):
    await perp(shared(Info(), address=None)).volume_quota()


async def test_an_unvalidated_volume_is_a_decimal():
  """Without validation `cumVlm` stays the wire's decimal string; `volume` is still a
  `Decimal`."""
  info = Info()
  info.limit.update(cumVlm='2345.123456789')

  quota = await perp(shared(info)).volume_quota()

  assert quota.volume == Decimal('2345.123456789')
  assert isinstance(quota.volume, Decimal)
