"""Rate-limit refusals surface as `RateLimited` on every order call and read."""

from decimal import Decimal

import pytest
from typed_evedex import (
  ApiError as ClientApiError,
  BadRequest as ClientBadRequest,
  RateLimited as ClientRateLimited,
)

from tribulnation.evedex.core import translate, wrap_exceptions
from tribulnation.evedex.market.markets import EvedexPerpMarket
from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  OrderNotFound,
  OrderRejected,
  RateLimited,
)
from tribulnation.sdk.market import Order

from .conftest import SELL_ID, Fake, order

BUY: Order = {'type': 'LIMIT', 'qty': '6', 'price': '0.95'}
"""A resting XRPUSD buy."""
MOVE: Order = {'type': 'LIMIT', 'qty': '-6', 'price': '0.95'}
"""A resting sell moved to 0.95: amendable in place."""


def too_many() -> ClientRateLimited:
  """What `typed_evedex` raises for an HTTP `429`."""
  return ClientRateLimited(429, 'Too Many Requests')


def market(fake: Fake) -> EvedexPerpMarket:
  """XRPUSD over the fake client."""
  return EvedexPerpMarket(shared=fake.shared(), name='XRPUSD')


async def test_a_rate_limited_placement_is_not_a_rejection(fake: Fake):
  """A `429` on `place_limit` is `RateLimited`, never `OrderRejected`."""
  fake.error = too_many()
  with pytest.raises(RateLimited) as caught:
    await market(fake).place_order(BUY)
  assert not isinstance(caught.value, OrderRejected)


async def test_a_rate_limited_cancel_is_not_order_not_found(fake: Fake):
  """A `429` on `cancel` is `RateLimited`, never `OrderNotFound`."""
  fake.error = too_many()
  with pytest.raises(RateLimited) as caught:
    await market(fake).cancel_order(SELL_ID)
  assert not isinstance(caught.value, OrderNotFound)


async def test_a_rate_limited_amend_is_rate_limited(fake: Fake):
  """A `429` on `replace_limit` is `RateLimited`, with no fallback sent."""
  fake.orders = [order(id=SELL_ID, status='NEW', unFilledQuantity=Decimal('6'))]
  fake.replace_error = too_many()
  with pytest.raises(RateLimited):
    await market(fake).replace_order(SELL_ID, MOVE)
  assert [name for name, _ in fake.calls] == ['replace_limit']


async def test_a_rate_limited_batch_amend_fails_every_entry(fake: Fake):
  """A `429` on `replace_limit_batch` is the `RateLimited` result of every entry."""
  fake.replace_error = too_many()
  results = await market(fake).replace_orders([(SELL_ID, MOVE), (SELL_ID, MOVE)])
  assert len(results) == 2
  assert all(isinstance(r, RateLimited) for r in results)


async def test_a_rate_limited_lookup_is_rate_limited(fake: Fake):
  """A `429` on `orders.get` is `RateLimited`, not an unknown order."""
  fake.error = too_many()
  with pytest.raises(RateLimited):
    await market(fake).query_order(SELL_ID)


@pytest.mark.parametrize(
  ('error', 'expected'),
  [
    (too_many(), RateLimited),
    (ClientApiError(429, 'Too Many Requests'), RateLimited),
    (ClientApiError({'code': 111, 'message': 'too many requests'}), RateLimited),
    (ClientApiError({'code': 100, 'message': 'internal server error'}), ApiError),
    (ClientApiError(503, 'Service Unavailable'), ApiError),
    (ClientBadRequest(400, {'label': 'insufficient_funds_error'}), BadRequest),
  ],
  ids=['429', '429 untyped', 'centrifugo 111', 'centrifugo other', '503', '400'],
)
def test_translate(error: Exception, expected: type[Exception]):
  """HTTP `429` and Centrifugo `111` are `RateLimited`; the rest keep their class."""
  translated = translate(error)
  assert translated is not None and type(translated) is expected
  assert translated.args == error.args


async def test_a_rate_limited_subscription_is_rate_limited():
  """A Centrifugo `111` refusing a subscription surfaces as `RateLimited`."""

  @wrap_exceptions
  async def subscribe():
    """Refuse the subscription."""
    raise ClientApiError({'channel': 'c', 'code': 111, 'message': 'too many requests'})

  with pytest.raises(RateLimited):
    await subscribe()
