"""Replacements: native amends in place, the cancel-then-place fallback, and failures."""

from decimal import Decimal

import pytest

from tribulnation.evedex.market.markets import EvedexPerpMarket
from tribulnation.sdk.core import ApiError, BadRequest, OrderNotFound
from tribulnation.sdk.market import Order, OrderResponse

from .conftest import BUY_ID, SELL_ID, Fake, order, refusal

RESTING = order(id=SELL_ID, status='NEW', unFilledQuantity=Decimal('6'))
"""A resting, unfilled XRPUSD limit sell of 6."""
MOVE: Order = {'type': 'LIMIT', 'qty': '-6', 'price': '0.95'}
"""The sell moved to 0.95."""


def market(fake: Fake) -> EvedexPerpMarket:
  """XRPUSD over the fake client."""
  return EvedexPerpMarket(shared=fake.shared(), name='XRPUSD')


def sent(fake: Fake) -> list[str]:
  """The names of the heavy calls sent: placements, replacements and cancels."""
  heavy = ('place_limit', 'replace_limit', 'replace_limit_batch', 'cancel')
  return [name for name, _ in fake.calls if name in heavy]


async def test_an_unfilled_limit_is_amended_in_place(fake: Fake):
  """One `replace_limit` with the unsigned size, no cancel or placement; the id is kept."""
  fake.orders = [RESTING]
  response = await market(fake).replace_order(SELL_ID, MOVE)
  assert sent(fake) == ['replace_limit']
  [(_, kwargs)] = [c for c in fake.calls if c[0] == 'replace_limit']
  assert kwargs == {
    'order_id': SELL_ID,
    'quantity': Decimal('6'),
    'limit_price': Decimal('0.95'),
  }
  assert response.id == SELL_ID and response.filled_qty is None


async def test_the_own_id_as_client_order_id_still_amends(fake: Fake):
  """Naming the kept id as the client order id changes nothing."""
  fake.orders = [RESTING]
  await market(fake).replace_order(SELL_ID, {**MOVE, 'client_order_id': SELL_ID})
  assert sent(fake) == ['replace_limit']


@pytest.mark.parametrize(
  'replacement',
  [
    {'type': 'LIMIT', 'qty': '6', 'price': '0.95'},
    {'type': 'MARKET', 'qty': '-6', 'price': '0.95'},
    {**MOVE, 'client_order_id': BUY_ID},
  ],
  ids=['other side', 'market', 'new client id'],
)
async def test_what_an_amend_cannot_express_is_cancelled_then_placed(
  fake: Fake, replacement: Order
):
  """The other side, an IOC and a new id take the SDK default; the id is the new order's."""
  fake.orders = [RESTING]
  response = await market(fake).replace_order(SELL_ID, replacement)
  assert sent(fake) == ['cancel', 'place_limit']
  assert response.id == BUY_ID


async def test_a_partly_filled_order_is_cancelled_then_placed(fake: Fake):
  """Whether the venue's quantity counts the filled part is unverified: no amend."""
  fake.orders = [order(id=SELL_ID, status='PARTIALLY_FILLED', unFilledQuantity=2)]
  response = await market(fake).replace_order(SELL_ID, MOVE)
  assert sent(fake) == ['cancel', 'place_limit'] and response.id == BUY_ID


@pytest.mark.parametrize('status', ['FILLED', 'CANCELLED'])
async def test_an_order_no_longer_resting_is_not_found(fake: Fake, status: str):
  """Nothing is sent, nothing placed."""
  fake.orders = [order(id=SELL_ID, status=status)]
  with pytest.raises(OrderNotFound):
    await market(fake).replace_order(SELL_ID, MOVE)
  assert sent(fake) == []


async def test_an_unknown_order_is_not_found(fake: Fake):
  """`order_not_found_error` at the lookup."""
  fake.error = refusal(404, 'order_not_found_error')
  with pytest.raises(OrderNotFound):
    await market(fake).replace_order(SELL_ID, MOVE)
  assert sent(fake) == []


async def test_an_order_gone_by_the_amend_is_not_found(fake: Fake):
  """The venue's `order_not_found_error` to the amend: nothing is placed instead."""
  fake.orders = [RESTING]
  fake.replace_error = refusal(404, 'order_not_found_error')
  with pytest.raises(OrderNotFound):
    await market(fake).replace_order(SELL_ID, MOVE)
  assert sent(fake) == ['replace_limit']


async def test_a_refused_amend_surfaces_without_fallback(fake: Fake):
  """Any other refusal is a `BadRequest`, never followed by a cancel or a placement."""
  fake.orders = [RESTING]
  fake.replace_error = refusal(400, 'mark_price_limit_exceeded_error')
  with pytest.raises(BadRequest) as info:
    await market(fake).replace_order(SELL_ID, MOVE)
  assert not isinstance(info.value, OrderNotFound)
  assert sent(fake) == ['replace_limit']


async def test_invalid_replacements_send_nothing(fake: Fake):
  """An off-grid price is refused before the lookup, so nothing is cancelled."""
  fake.orders = [RESTING]
  with pytest.raises(ValueError):
    await market(fake).replace_order(SELL_ID, {**MOVE, 'price': '0.95001'})
  assert fake.calls == []


async def test_batch_replaces_amend_together_and_report_each_entry(fake: Fake):
  """Amendable entries go in one `replace_limit_batch`; the others get their own
  result, in input order."""
  ids = [f'00483:{n:026x}' for n in range(5)]
  fake.orders = [
    order(id=ids[0], status='NEW', unFilledQuantity=Decimal('6')),
    order(id=ids[1], status='NEW', unFilledQuantity=Decimal('6')),
    order(id=ids[2], status='FILLED'),
    order(id=ids[3], status='PARTIALLY_FILLED', unFilledQuantity=Decimal('2')),
  ]
  fake.replaced = [
    {'orderId': ids[0], 'success': True},
    {'orderId': ids[1], 'success': False, 'failReason': 'Order not found'},
  ]
  results = await market(fake).replace_orders(
    [
      (ids[0], MOVE),
      (ids[1], MOVE),
      (ids[2], MOVE),
      (ids[3], MOVE),
      (ids[4], {'type': 'POST_ONLY', 'qty': '-6', 'price': '0.95'}),
    ]
  )
  [(_, (instrument, items))] = [c for c in fake.calls if c[0] == 'replace_limit_batch']
  assert instrument == 'XRPUSD' and [i['orderId'] for i in items] == ids[:2]
  assert items[0]['quantity'] == Decimal('6')
  ok, missing, filled, partial, post = results
  assert isinstance(ok, OrderResponse) and ok.id == ids[0]
  assert isinstance(missing, OrderNotFound) and isinstance(filled, OrderNotFound)
  assert isinstance(partial, OrderResponse) and partial.id == BUY_ID
  assert isinstance(post, NotImplementedError)
  assert sent(fake) == ['replace_limit_batch', 'cancel', 'place_limit']


async def test_batch_failures_other_than_not_found_are_api_errors(fake: Fake):
  """The order may still rest, so it is not `OrderNotFound`; a refused request is
  every entry's error."""
  fake.orders = [RESTING]
  fake.replaced = [{'orderId': SELL_ID, 'success': False, 'failReason': 'Too late'}]
  [result] = await market(fake).replace_orders([(SELL_ID, MOVE)])
  assert isinstance(result, ApiError) and not isinstance(result, OrderNotFound)
  fake.replace_error = refusal(400, 'some_error')
  [result] = await market(fake).replace_orders([(SELL_ID, MOVE)])
  assert isinstance(result, BadRequest)
