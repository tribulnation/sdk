"""`Market.cancel_all_after`: the default's `NotSupported` and `CancelAfter.checked`'s bounds."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from typing_extensions import Any, cast

from tribulnation.sdk import BadRequest, NotSupported
from tribulnation.sdk.market import CancelAfter, Market


async def test_default_raises_not_supported():
  """A venue without a timer answers `NotSupported`, also a `NotImplementedError`."""
  with pytest.raises(NotImplementedError, match='test:perp:BTC') as raised:
    await Market.cancel_all_after(cast(Any, SimpleNamespace(id='test:perp:BTC')), 30)
  assert type(raised.value) is NotSupported


def test_checked_sets_the_deadline_from_now():
  """An armed timer's deadline is `seconds` from the call, in UTC."""
  before = datetime.now(timezone.utc)
  timer = CancelAfter.checked(30, scope='market', min_seconds=5, max_seconds=60)
  after = datetime.now(timezone.utc)

  assert timer.scope == 'market'
  assert timer.deadline is not None
  assert (
    before + timedelta(seconds=30) <= timer.deadline <= after + timedelta(seconds=30)
  )
  assert (timer.min_seconds, timer.max_seconds) == (5, 60)


def test_zero_disarms_whatever_the_minimum():
  """`0` disarms: no deadline, and the venue's minimum does not apply."""
  timer = CancelAfter.checked(0, scope='account', min_seconds=300)

  assert timer.deadline is None


@pytest.mark.parametrize('seconds', [-1, 4.9, 61])
def test_out_of_bounds_is_a_bad_request(seconds: float):
  """Negative, below the minimum or above the maximum: refused, not clamped."""
  with pytest.raises(BadRequest):
    CancelAfter.checked(seconds, scope='market', min_seconds=5, max_seconds=60)


@pytest.mark.parametrize('seconds', [float('nan'), float('inf')])
def test_unbounded_timer_refuses_non_finite(seconds: float):
  """Without bounds, a non-finite `seconds` is still a `BadRequest`."""
  with pytest.raises(BadRequest):
    CancelAfter.checked(seconds, scope='market')
