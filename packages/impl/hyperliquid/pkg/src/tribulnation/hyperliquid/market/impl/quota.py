"""The account's volume quota: its `/exchange` request budget (`userRateLimit`).

References:
  - [Hyperliquid rate limits](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits)
"""

from datetime import timedelta
from decimal import Decimal

from tribulnation.sdk.market import VolumeQuota

from tribulnation.hyperliquid.core import wrap_exceptions
from .mixin import SharedMixin


@wrap_exceptions
async def volume_quota(
  self: SharedMixin, *, ttl: timedelta | None = None
) -> VolumeQuota:
  """The requests the account may still send to `/exchange` before Hyperliquid
  throttles it to one every 10 seconds.

  Hyperliquid grants a request per USD traded, plus a starting buffer (`nRequestsCap`),
  and carries unused reserved requests over (`nRequestsSurplus`): `remaining` is
  `cap + surplus - used`, never below zero. Cancels have a higher limit of their own,
  not reported here. Perpetual and spot exchanges answer the same.
  """
  observed_at, limit = await self.shared.user_rate_limit(ttl=ttl)
  cap, used = limit['nRequestsCap'], limit['nRequestsUsed']
  return VolumeQuota(
    remaining=max(0, cap + limit['nRequestsSurplus'] - used),
    observed_at=observed_at,
    cap=cap,
    used=used,
    volume=Decimal(limit['cumVlm']),
  )
