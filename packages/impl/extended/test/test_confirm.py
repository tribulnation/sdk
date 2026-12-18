"""`place_order(..., confirm=...)` over Extended's asynchronous acceptance."""

from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any

from tribulnation.extended.market.markets import ExtendedPerpMarket
from tribulnation.sdk.core import OrderRejected
from tribulnation.sdk.market import Order

from .test_orders import ETH, Client, Orders, shared, venue_error

PLACED = 2112522693715927040
"""The id the fake client accepts every order with."""
WAIT = timedelta(seconds=5)
"""A confirmation timeout far above the stubs' answers."""
SELL: Order = {'type': 'MARKET', 'qty': '-0.5', 'price': '2400'}
BUY: Order = {'type': 'MARKET', 'qty': '0.5', 'price': '2600'}


def row(status: str, filled: str | None, *, side: str = 'SELL') -> dict[str, Any]:
  """The accepted order as `account.order` returns it."""
  out: dict[str, Any] = {
    'id': PLACED,
    'market': ETH,
    'type': 'MARKET',
    'side': side,
    'status': status,
    'price': Decimal('2400'),
    'qty': Decimal('0.5'),
    'timeInForce': 'IOC',
  }
  if filled is not None:
    out['filledQty'] = Decimal(filled)
  return out


class Lookups:
  """`account.order` answering `answers` in turn, the last one repeated."""

  def __init__(self, answers: list[dict[str, Any] | None | Exception]):
    self.answers = answers
    self.ids: list[int] = []

  async def order(self, id: int) -> dict[str, Any] | None:
    """The next answer for `id`."""
    self.ids.append(id)
    answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
    if isinstance(answer, Exception):
      raise answer
    return answer


def market(
  answers: list[dict[str, Any] | None | Exception], client: Client | None = None
) -> tuple[ExtendedPerpMarket, Client, Lookups]:
  """ETH-USD over a fake client whose order lookups answer `answers`."""
  client = client or Client()
  lookups = Lookups(answers)
  client.account.order = lookups.order  # pyright: ignore[reportAttributeAccessIssue]
  return ExtendedPerpMarket(shared=shared(client), name=ETH), client, lookups


def test_extended_confirms_orders():
  """`place_order` takes `confirm` and `query_order` reads finished orders."""
  m, _, _ = market([None])
  assert m.confirms_orders()


async def test_without_confirm_the_acceptance_is_returned_as_is():
  """No `confirm`: no lookup, and `filled_qty` stays `None`."""
  m, client, lookups = market([row('FILLED', '0.5')])
  response = await m.place_order(SELL)
  assert response.id == str(PLACED) and response.filled_qty is None
  assert lookups.ids == []
  ((endpoint, request),) = client.orders.calls
  assert endpoint == 'create'
  assert (request['type'], request['timeInForce']) == ('MARKET', 'IOC')


async def test_a_new_order_is_polled_until_final():
  """An unknown id (`None`) and a live order are not final; the fill is unsigned."""
  m, _, lookups = market(
    [None, row('PARTIALLY_FILLED', '0.2'), row('CANCELLED', '0.3')]
  )
  confirmed = await m.place_order(SELL, confirm=WAIT)
  assert confirmed.id == str(PLACED)
  assert confirmed.filled_qty == Decimal('0.3')
  assert lookups.ids == [PLACED] * 3


@pytest.mark.parametrize(
  ('status', 'filled', 'side', 'expected'),
  [
    ('FILLED', '0.5', 'BUY', '0.5'),
    ('FILLED', '0.5', 'SELL', '0.5'),
    ('CANCELLED', '0.1', 'SELL', '0.1'),
    ('EXPIRED', '0', 'BUY', '0'),
    ('REJECTED', None, 'SELL', '0'),
  ],
)
async def test_final_statuses_confirm_the_unsigned_fill(
  status: str, filled: str | None, side: str, expected: str
):
  """`FILLED`, `CANCELLED`, `EXPIRED` and `REJECTED` are final, with the total fill
  unsigned whatever the side; a missing `filledQty` is `0`."""
  m, _, _ = market([row(status, filled, side=side)])
  order = BUY if side == 'BUY' else SELL
  confirmed = await m.place_order(order, confirm=WAIT)
  assert confirmed.filled_qty == Decimal(expected)


async def test_an_engine_rejection_confirms_zero():
  """A matching-engine refusal after acceptance (`REJECTED`, nothing filled) confirms a
  fill of `0` instead of raising: the venue accepted the order first."""
  rejected: dict[str, Any] = {
    **row('REJECTED', '0'),
    'statusReason': 'NOT_ENOUGH_FUNDS',
  }
  m, _, _ = market([rejected])
  confirmed = await m.place_order(SELL, confirm=WAIT)
  assert confirmed.filled_qty == Decimal('0')


async def test_a_failed_lookup_is_retried():
  """A read error while polling does not lose the order: the next read answers."""
  m, _, lookups = market([venue_error(503, None), row('FILLED', '0.5')])
  confirmed = await m.place_order(SELL, confirm=WAIT)
  assert confirmed.filled_qty == Decimal('0.5')
  assert len(lookups.ids) == 2


async def test_an_order_never_final_gives_no_fill():
  """Still active at the timeout: the acceptance comes back with `filled_qty` `None`."""
  m, _, _ = market([row('NEW', '0')])
  response = await m.place_order(SELL, confirm=timedelta(milliseconds=200))
  assert response.id == str(PLACED) and response.filled_qty is None
  assert response.details == {'id': PLACED, 'externalId': 'hash'}


async def test_a_coded_refusal_still_raises_before_confirming():
  """A refusal the venue answers with an error code raises `OrderRejected` with
  `confirm` too, and nothing is looked up."""
  client = Client(orders=Orders(error=venue_error(400, 1140)))
  m, _, lookups = market([row('FILLED', '0.5')], client)
  with pytest.raises(OrderRejected):
    await m.place_order(SELL, confirm=WAIT)
  assert lookups.ids == []


async def test_another_markets_order_is_not_final():
  """A lookup answering another market's order is `None` to `query_order`, so not
  taken as this order's fill."""
  m, _, _ = market([{**row('FILLED', '0.5'), 'market': 'BTC-USD'}])
  response = await m.place_order(SELL, confirm=timedelta(milliseconds=200))
  assert response.filled_qty is None
