"""Track the volume quota Lighter reports, log it throttled, and answer `volume_quota`.

A Plus or Premium account spends volume quota on creates, modifies and cancel-alls;
every `sendTx` and `sendTxBatch` reply carries what remains (`volume_quota_remaining`),
except the free transaction Lighter allows every 15 seconds. `accountLimits` reads it
on demand, with the cap trading refills it to, and says the account's tier: Lighter
enforces no quota on Standard accounts.

References:
  - [Lighter volume quota](https://docs.lighter.xyz/developers/reference/volume-quota.md)
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import time

from typing_extensions import Callable, Mapping
from typed_lighter.api.account.limits import AccountLimits
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.market import VolumeQuota

log = logging.getLogger(__name__)

LOG_INTERVAL = 600.0
"""Seconds between INFO logs of an unchanged-enough quota."""
LOG_STEP = 500
"""A quota this far from the last logged one is logged at once."""
LOW_THRESHOLD = 2_000
"""Below this, the quota logs at WARNING instead of INFO."""
LOW_INTERVAL = 60.0
"""Seconds between WARNING logs of a low quota."""
STANDARD = 'standard'
"""`user_tier` of a Standard account, on which Lighter enforces no volume quota."""
LIMITS_TTL = timedelta(minutes=10)
"""How long an `accountLimits` read vouches for the account's tier and cap: past it,
`QuotaLog.recent` answers nothing, so the next read refreshes them."""


def utc_now() -> datetime:
  """The current time, in UTC."""
  return datetime.now(timezone.utc)


@dataclass(kw_only=True)
class QuotaLog:
  """Track one account's remaining volume quota, log it throttled, and keep the latest
  observation for `volume_quota`.

  At INFO: the first quota seen, then whenever `interval` seconds passed or it moved
  by `step` or more since the last log. At WARNING, instead: a quota below
  `threshold`, as soon as it drops below, then at most once per `low_interval` seconds.
  """

  account: str = 'lighter'
  """Account the quota belongs to, named in each log."""
  interval: float = LOG_INTERVAL
  step: int = LOG_STEP
  threshold: int = LOW_THRESHOLD
  low_interval: float = LOW_INTERVAL
  clock: Callable[[], float] = time.monotonic
  """Monotonic seconds, for the throttles."""
  now: Callable[[], datetime] = utc_now
  """Wall-clock time, for `observed_at`."""
  remaining: int | None = None
  """The latest quota reported."""
  observed_at: datetime | None = None
  """When `remaining` was reported."""
  cap: int | None = None
  """The refill cap `accountLimits` last reported (`volume_quota_cap`)."""
  enforced: bool | None = None
  """Whether the last `accountLimits` read found the account on a tier Lighter enforces
  a quota on (Plus or Premium); `None` before the first read."""
  limits_at: datetime | None = None
  """When the `accountLimits` answer that set `enforced` and `cap` was read."""
  logged: int | None = None
  """The quota last logged."""
  logged_at: float | None = None
  """When the quota was last logged, on `clock`."""

  def record(self, response: Mapping[str, object]):
    """Note the quota of a `sendTx`-shaped reply, logging it if due."""
    remaining = response.get('volume_quota_remaining')
    if isinstance(remaining, int):
      self.update(remaining)

  def update(self, remaining: int, *, observed_at: datetime | None = None):
    """Note `remaining`, reported at `observed_at` (now when omitted), logging it if due."""
    self.remaining = remaining
    self.observed_at = observed_at or self.now()
    now = self.clock()
    if remaining < self.threshold:
      if self.due(now, self.low_interval) or not self.was_low():
        log.warning(
          'Lighter volume quota remaining: %d (%s, below %d)',
          remaining,
          self.account,
          self.threshold,
        )
        self.mark(remaining, now)
    elif self.due(now, self.interval) or self.moved(remaining):
      log.info('Lighter volume quota remaining: %d (%s)', remaining, self.account)
      self.mark(remaining, now)

  def note_limits(
    self, limits: AccountLimits, *, observed_at: datetime
  ) -> VolumeQuota | None:
    """Note an `accountLimits` answer read at `observed_at`: the account's quota, or
    `None` on a Standard account, on which Lighter enforces none.

    The answer's quota is noted unless an order reply reported one since. An answer
    without `volume_quota_remaining` on a Plus or Premium account leaves the last order
    reply's quota as the answer.

    Raises:
      ApiError: A Plus or Premium answer without the quota, and no order reply has
        reported one.
    """
    self.enforced = limits['user_tier'].lower() != STANDARD
    if self.limits_at is None or observed_at >= self.limits_at:
      self.limits_at = observed_at
    if not self.enforced:
      return None
    remaining = whole(limits.get('volume_quota_remaining'))
    if remaining is not None:
      self.cap = whole(limits.get('volume_quota_cap'))
      if self.observed_at is None or observed_at >= self.observed_at:
        self.update(remaining, observed_at=observed_at)
    if (quota := self.snapshot()) is None:
      raise ApiError(
        f'Lighter accountLimits reported no volume quota for a {limits["user_tier"]} '
        'account, and no order reply has'
      )
    return quota

  def recent(self, ttl: timedelta) -> VolumeQuota | None:
    """The quota last noted, if Lighter enforces one on the account, it was reported
    less than `ttl` ago, and `accountLimits` vouched for the tier and cap less than
    `LIMITS_TTL` ago."""
    now = self.now()
    if self.limits_at is None or now - self.limits_at >= LIMITS_TTL:
      return None
    quota = self.snapshot() if self.enforced else None
    if quota is not None and now - quota.observed_at < ttl:
      return quota

  def snapshot(self) -> VolumeQuota | None:
    """The quota last noted, with the last cap read; `None` before any."""
    if self.remaining is not None and self.observed_at is not None:
      return VolumeQuota(
        remaining=self.remaining, observed_at=self.observed_at, cap=self.cap
      )

  def due(self, now: float, interval: float) -> bool:
    """Whether nothing was logged yet, or `interval` seconds passed since."""
    return self.logged_at is None or now - self.logged_at >= interval

  def was_low(self) -> bool:
    """Whether the quota last logged was below `threshold`."""
    return self.logged is not None and self.logged < self.threshold

  def moved(self, remaining: int) -> bool:
    """Whether `remaining` is `step` or more from the quota last logged."""
    return self.logged is not None and abs(remaining - self.logged) >= self.step

  def mark(self, remaining: int, now: float):
    """Remember what was logged, and when."""
    self.logged = remaining
    self.logged_at = now


def whole(value: int | str | None) -> int | None:
  """A whole-number field of a Lighter answer, which the wire carries as a string
  (unvalidated answers keep it one)."""
  if value is not None:
    return int(value)
