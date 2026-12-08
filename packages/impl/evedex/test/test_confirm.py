"""`place_order(..., confirm=...)` over EVEDEX's asynchronous placement."""

from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any

from tribulnation.evedex.market.markets import EvedexPerpMarket
from tribulnation.sdk.core import OrderRejected
from tribulnation.sdk.market import Order, Settings

from .conftest import BUY_ID, SELL_ID, Fake, order, refusal

WAIT = timedelta(seconds=5)
"""A confirmation timeout far above the stubs' answers."""
IOC: Settings = {'evedex': {'time_in_force': 'IOC'}}
SELL: Order = {'type': 'LIMIT', 'qty': '-6', 'price': '0.95'}


def market(fake: Fake, answers: list[dict[str, Any] | Exception]) -> EvedexPerpMarket:
  """XRPUSD over the fake client, whose `orders.get` answers `answers` in turn, the
  last one repeated."""
  shared = fake.shared()

  async def get(order_id: str) -> Any:
    fake.calls.append(('get', order_id))
    answer = answers.pop(0) if len(answers) > 1 else answers[0]
    if isinstance(answer, Exception):
      raise answer
    return answer

  shared.client.exchange.orders.get = get  # pyright: ignore[reportAttributeAccessIssue]
  return EvedexPerpMarket(shared=shared, name='XRPUSD')


def lookups(fake: Fake) -> int:
  """How many `orders.get` calls were made."""
  return sum(name == 'get' for name, _ in fake.calls)


async def test_a_new_ioc_is_polled_until_cancelled(fake: Fake):
  """The usual `NEW` reply is polled; the IOC's final fill comes back unsigned."""
  fake.placed = order(status='NEW', unFilledQuantity=Decimal('6'))
  m = market(
    fake,
    [
      order(status='NEW', unFilledQuantity=Decimal('6')),
      order(status='CANCELLED', unFilledQuantity=Decimal('2.5')),
    ],
  )

  confirmed = await m.place_order(SELL, settings=IOC, confirm=WAIT)
  assert confirmed.id == SELL_ID
  assert confirmed.filled_qty == Decimal('3.5')
  assert lookups(fake) == 2


async def test_an_order_not_known_yet_is_waited_for(fake: Fake):
  """`order_not_found_error` right after placement is the venue's lag, not an answer."""
  fake.placed = order(status='NEW', unFilledQuantity=Decimal('6'))
  m = market(fake, [refusal(404, 'order_not_found_error'), order(status='FILLED')])

  confirmed = await m.place_order(SELL, settings=IOC, confirm=WAIT)

  assert confirmed.filled_qty == Decimal('6')


async def test_an_ioc_that_matched_nothing_confirms_zero(fake: Fake):
  """Polled to `CANCELLED` with nothing filled, an IOC confirms a fill of 0."""
  fake.placed = order(status='NEW', unFilledQuantity=Decimal('6'))
  m = market(fake, [order(status='CANCELLED', unFilledQuantity=Decimal('6'))])

  confirmed = await m.place_order(SELL, settings=IOC, confirm=WAIT)

  assert confirmed.filled_qty == Decimal('0')


async def test_a_reply_already_done_needs_no_lookup(fake: Fake):
  """A reply showing the order done is its total fill."""
  fake.placed = order(id=BUY_ID, side='BUY', status='FILLED')
  m = market(fake, [order(id=BUY_ID, side='BUY', status='NEW')])

  confirmed = await m.place_order(
    {'type': 'LIMIT', 'qty': '6', 'price': '0.95'}, settings=IOC, confirm=WAIT
  )

  assert confirmed.filled_qty == Decimal('6')
  assert lookups(fake) == 0


async def test_a_reply_done_with_nothing_filled_still_rejects(fake: Fake):
  """A reply already `CANCELLED` with nothing filled raises `OrderRejected`, as without
  `confirm`."""
  fake.placed = order(status='CANCELLED', unFilledQuantity=Decimal('6'))
  m = market(fake, [order(status='NEW')])

  with pytest.raises(OrderRejected):
    await m.place_order(SELL, settings=IOC, confirm=WAIT)
  assert lookups(fake) == 0


async def test_an_order_never_done_gives_no_fill(fake: Fake):
  """An order still active at the timeout returns its id and no fill."""
  fake.placed = order(status='NEW', unFilledQuantity=Decimal('6'))
  m = market(fake, [order(status='NEW', unFilledQuantity=Decimal('6'))])

  response = await m.place_order(
    SELL, settings=IOC, confirm=timedelta(milliseconds=300)
  )

  assert response.filled_qty is None
  assert response.id == SELL_ID
  assert response.details == fake.placed
