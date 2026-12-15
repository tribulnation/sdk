"""`volume_quota` from order replies and `accountLimits`."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing_extensions import Any, cast

import pytest
from typed_lighter import Lighter

from tribulnation.lighter.core import Shared
from tribulnation.lighter.market.exchanges import (
  LighterPerpExchange,
  LighterSpotExchange,
)
from tribulnation.lighter.quota import LIMITS_TTL, QuotaLog
from tribulnation.sdk import ApiError, AuthError
from tribulnation.sdk.market import VolumeQuota

T = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
S = timedelta(seconds=1)
PREMIUM: dict[str, Any] = {
  'code': 200,
  'user_tier': 'premium',
  'volume_quota_remaining': 10780,
  'volume_quota_cap': 15_000_000,
}


@dataclass
class Clock:
  """A wall clock the test moves by hand."""

  now: datetime = T

  def __call__(self) -> datetime:
    """The current fixture time."""
    return self.now


@dataclass
class Account:
  """Answer `accountLimits` from `limits`, recording the account of each request."""

  limits: dict[str, Any] = field(default_factory=lambda: dict(PREMIUM))
  requests: list[int] = field(default_factory=list[int])
  error: Exception | None = None

  async def get_limits(self, account_index: int) -> dict[str, Any]:
    """Record the request; answer `limits` or raise `error`."""
    self.requests.append(account_index)
    if self.error is not None:
      raise self.error
    return dict(self.limits)


def shared(account: Account, *, account_index: int | None = 7) -> Shared:
  """An account over a fake client whose wall clock the test moves."""
  client = SimpleNamespace(
    account_index=account_index,
    api=SimpleNamespace(account=SimpleNamespace(limits=account.get_limits)),
  )
  s = Shared(client=cast(Lighter, client))
  s.batcher.quota.now = Clock()
  return s


def clock(s: Shared) -> Clock:
  """The fake wall clock of `s`."""
  return cast(Clock, s.batcher.quota.now)


async def test_reads_the_quota_and_cap_from_account_limits():
  """A Premium account answers `accountLimits`' quota and cap, read now."""
  account = Account()
  s = shared(account)

  quota = await s.volume_quota(ttl=None)

  assert quota == VolumeQuota(remaining=10780, observed_at=T, cap=15_000_000)
  assert account.requests == [7]


@pytest.mark.parametrize(
  'limits',
  [
    {'code': 200, 'user_tier': 'standard', 'volume_quota_remaining': 1000},
    {'code': 200, 'user_tier': 'Standard', 'volume_quota_remaining': 1000},
  ],
  ids=['standard', 'standard-capitalised'],
)
async def test_an_account_without_an_enforced_quota_answers_none(
  limits: dict[str, Any],
):
  """Lighter enforces no quota on Standard accounts."""
  s = shared(Account(limits=limits))

  assert await s.volume_quota(ttl=None) is None


async def test_wire_strings_read_as_integers():
  """Unvalidated answers keep the wire's integer strings; the quota holds integers."""
  limits = {
    **PREMIUM,
    'volume_quota_remaining': '10780',
    'volume_quota_cap': '15000000',
  }
  s = shared(Account(limits=limits))

  quota = await s.volume_quota(ttl=None)

  assert quota == VolumeQuota(remaining=10780, observed_at=T, cap=15_000_000)
  assert quota is not None and isinstance(quota.remaining, int)


async def test_limits_without_the_quota_answer_the_last_order_reply():
  """A Premium answer without `volume_quota_remaining` still has a quota: the one the
  last order reply reported, never `None`."""
  account = Account(limits={'code': 200, 'user_tier': 'premium'})
  s = shared(account)
  s.batcher.quota.record({'code': 200, 'volume_quota_remaining': 10779})
  clock(s).now = T + 5 * S

  assert await s.volume_quota(ttl=None) == VolumeQuota(remaining=10779, observed_at=T)
  assert await s.volume_quota(ttl=60 * S) == VolumeQuota(remaining=10779, observed_at=T)
  assert account.requests == [7]


async def test_limits_without_the_quota_and_no_reply_raise():
  """A Premium answer without the quota, before any order reply, raises: the account has
  a quota the adapter cannot read."""
  s = shared(Account(limits={'code': 200, 'user_tier': 'premium'}))

  with pytest.raises(ApiError, match='no volume quota'):
    await s.volume_quota(ttl=None)


async def test_tier_and_cap_are_read_again_past_limits_ttl():
  """Order replies keep `remaining` fresh, but past `LIMITS_TTL` `accountLimits` is read
  again, so a tier or cap change shows."""
  account = Account()
  s = shared(account)
  await s.volume_quota(ttl=None)
  account.limits = {'code': 200, 'user_tier': 'standard'}

  clock(s).now = T + LIMITS_TTL - S
  s.batcher.quota.record({'code': 200, 'volume_quota_remaining': 10779})
  assert await s.volume_quota(ttl=60 * S) == VolumeQuota(
    remaining=10779, observed_at=T + LIMITS_TTL - S, cap=15_000_000
  )
  assert account.requests == [7]

  clock(s).now = T + LIMITS_TTL + S
  s.batcher.quota.record({'code': 200, 'volume_quota_remaining': 10778})
  s.reads.forget(('accountLimits', 7))  # its stored answer expired with the clock too
  assert await s.volume_quota(ttl=60 * S) is None
  assert account.requests == [7, 7]


async def test_order_replies_answer_within_ttl():
  """Once the account is known to have a quota, a recent order reply answers without a
  request."""
  account = Account()
  s = shared(account)
  await s.volume_quota(ttl=None)

  clock(s).now = T + 5 * S
  s.batcher.quota.record({'code': 200, 'volume_quota_remaining': 10779})
  clock(s).now = T + 30 * S

  quota = await s.volume_quota(ttl=60 * S)

  assert quota == VolumeQuota(remaining=10779, observed_at=T + 5 * S, cap=15_000_000)
  assert account.requests == [7]


async def test_a_reply_older_than_ttl_reads_account_limits():
  """An order reply older than `ttl` is not enough: `accountLimits` is read again."""
  account = Account()
  s = shared(account)
  await s.volume_quota(ttl=None)
  s.batcher.quota.record({'code': 200, 'volume_quota_remaining': 10779})
  account.limits['volume_quota_remaining'] = 10500
  clock(s).now = T + 90 * S
  s.reads.forget(('accountLimits', 7))  # its stored answer expired with the clock too

  quota = await s.volume_quota(ttl=60 * S)

  assert quota == VolumeQuota(remaining=10500, observed_at=T + 90 * S, cap=15_000_000)
  assert account.requests == [7, 7]


async def test_replies_before_the_first_read_do_not_answer():
  """Order replies alone don't say the account's tier: the first read asks the venue."""
  account = Account(limits={'code': 200, 'user_tier': 'standard'})
  s = shared(account)
  s.batcher.quota.record({'code': 200, 'volume_quota_remaining': 1000})

  assert await s.volume_quota(ttl=60 * S) is None
  assert account.requests == [7]


async def test_no_quota_is_shared_within_ttl():
  """A Standard account's `None` is reused within `ttl`, so a gauge sends one request."""
  account = Account(limits={'code': 200, 'user_tier': 'standard'})
  s = shared(account)

  assert await s.volume_quota(ttl=60 * S) is None
  assert await s.volume_quota(ttl=60 * S) is None
  assert account.requests == [7]


async def test_no_ttl_always_asks_the_venue():
  """`ttl=None` reads `accountLimits` every time, recent replies notwithstanding."""
  account = Account()
  s = shared(account)
  await s.volume_quota(ttl=None)
  s.batcher.quota.record({'code': 200, 'volume_quota_remaining': 10779})

  await s.volume_quota(ttl=None)

  assert account.requests == [7, 7]


async def test_a_failed_read_raises():
  """A failed read raises; it never answers `None`."""
  s = shared(Account(error=RuntimeError('boom')))

  with pytest.raises(RuntimeError, match='boom'):
    await s.volume_quota(ttl=None)


async def test_needs_the_credentials_account():
  """`accountLimits` is token-gated: an address-only account raises `AuthError`."""
  account = Account()
  s = shared(account, account_index=None)

  with pytest.raises(AuthError):
    await s.volume_quota(ttl=None)
  assert account.requests == []


async def test_both_exchanges_answer_the_account_quota():
  """Perpetual and spot exchanges share the account's quota and its cache."""
  account = Account()
  s = shared(account)

  perp = await LighterPerpExchange(shared=s).volume_quota()
  spot = await LighterSpotExchange(shared=s).volume_quota(ttl=60 * S)

  assert perp == spot == VolumeQuota(remaining=10780, observed_at=T, cap=15_000_000)
  assert account.requests == [7]


def test_an_older_read_keeps_a_newer_reply():
  """An `accountLimits` answer older than the last order reply keeps the reply's quota."""
  quotas = QuotaLog(now=Clock(T + 10 * S))
  quotas.update(9000, observed_at=T + 5 * S)

  quota = quotas.note_limits(cast(Any, PREMIUM), observed_at=T)

  assert quota == VolumeQuota(remaining=9000, observed_at=T + 5 * S, cap=15_000_000)
