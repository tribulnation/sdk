"""`Exchange.volume_quota`: the default's `None` and the `VolumeQuota` record."""

import dataclasses
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from typing_extensions import Any, cast

from tribulnation.sdk.market import Exchange, VolumeQuota

T = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)


async def test_default_answers_no_quota():
  """A venue without a volume quota answers `None`, whatever the `ttl`."""
  exchange = cast(Any, SimpleNamespace(id='test:perp'))
  assert await Exchange.volume_quota(exchange) is None
  assert await Exchange.volume_quota(exchange, ttl=timedelta(seconds=30)) is None


def test_only_remaining_and_observed_at_are_required():
  """`cap`, `used` and `volume` default to unknown."""
  quota = VolumeQuota(remaining=10780, observed_at=T)
  assert (quota.cap, quota.used, quota.volume) == (None, None, None)


def test_is_frozen():
  """A read quota is a value: it cannot be changed in place."""
  quota = VolumeQuota(remaining=1, observed_at=T, volume=Decimal('2.5'))
  with pytest.raises(dataclasses.FrozenInstanceError):
    quota.remaining = 2  # type: ignore[misc]
