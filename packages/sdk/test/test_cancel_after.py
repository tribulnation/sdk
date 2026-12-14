"""`Market.cancel_all_after`: the default's `NotSupported` and `CancelAfter.checked`'s bounds."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from typing_extensions import Any, cast

from tribulnation.sdk import BadRequest, NotSupported
from tribulnation.sdk.market import CancelAfter, Market

S = timedelta(seconds=1)


async def test_default_raises_not_supported():
  """A venue without a timer answers `NotSupported`, also a `NotImplementedError`."""
  with pytest.raises(NotImplementedError, match='test:perp:BTC') as raised:
    await Market.cancel_all_after(
      cast(Any, SimpleNamespace(id='test:perp:BTC')), 30 * S
    )
  assert type(raised.value) is NotSupported


def test_checked_sets_the_deadline_from_now():
  """An armed timer's deadline is `after` from the call, in UTC."""
  before = datetime.now(timezone.utc)
  timer = CancelAfter.checked(30 * S, scope='market', min_after=5 * S, max_after=60 * S)
  end = datetime.now(timezone.utc)

  assert timer.scope == 'market'
  assert timer.deadline is not None
  assert before + 30 * S <= timer.deadline <= end + 30 * S
  assert (timer.min_after, timer.max_after) == (5 * S, 60 * S)


def test_zero_disarms_whatever_the_minimum():
  """`timedelta(0)` disarms: no deadline, and the venue's minimum does not apply."""
  timer = CancelAfter.checked(timedelta(0), scope='account', min_after=300 * S)

  assert timer.deadline is None


@pytest.mark.parametrize(
  'after', [-S, timedelta(microseconds=-1), timedelta(seconds=4.9), 61 * S]
)
def test_out_of_bounds_is_a_bad_request(after: timedelta):
  """Negative, below the minimum or above the maximum: refused, not clamped."""
  with pytest.raises(BadRequest):
    CancelAfter.checked(after, scope='market', min_after=5 * S, max_after=60 * S)


def test_unbounded_timer_refuses_negative():
  """Without bounds, a negative `after` is still a `BadRequest`."""
  with pytest.raises(BadRequest):
    CancelAfter.checked(-S, scope='market')
