"""What the answer to an order means, and replacing one."""

from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_gate.core.envelope import error as gate_error
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.market import Market, Order, PerpMarket, SpotMarket

from .fakes import Answers, Api

ORDER: Order = {
  'type': 'LIMIT',
  'qty': '0.05',
  'price': '50000',
  'client_order_id': 't-mine',
}
REDUCE: Any = {'gate': {'reduce_only': True}}


@pytest.fixture
def spot_orders(api: Api) -> Answers:
  """Orders on pairs, which all rest."""
  answer: dict[str, Any] = {
    'id': '7',
    'status': 'open',
    'amount': Decimal(1),
    'left': Decimal(1),
  }
  return api('spot.create_order', Answers(answer))


@pytest.fixture
def perp_orders(api: Api) -> Answers:
  """Orders on contracts, which all rest."""
  answer: dict[str, Any] = {
    'id': 7,
    'status': 'open',
    'size': Decimal(5),
    'left': Decimal(5),
  }
  return api('futures.create_order', Answers(answer))


def sent(orders: Answers) -> dict[str, Any]:
  """The only order sent."""
  [call] = orders.calls
  return call['args'][0]


ENDED = [
  ('3', '0', '0.03'),
  ('3', '1', '0.02'),
  ('3', '3', '0'),
  ('-3', '-1', '0.02'),
  ('-3', '1', '0.02'),
]


@pytest.mark.parametrize(('size', 'left', 'filled'), ENDED)
async def test_what_a_perp_order_filled(
  perp: PerpMarket, api: Api, size: str, left: str, filled: str
):
  """In base units and unsigned, in full, in part or not at all: never an error."""
  answer: dict[str, Any] = {
    'id': 7,
    'status': 'finished',
    'size': Decimal(size),
    'left': Decimal(left),
  }
  api('futures.create_order', Answers(answer))
  response = await perp.place_order({**ORDER, 'type': 'MARKET'})
  assert (response.id, response.filled_qty) == ('7', Decimal(filled))
  assert response.details == answer


@pytest.mark.parametrize('status', ['closed', 'cancelled'])
async def test_what_a_spot_order_filled(spot: SpotMarket, api: Api, status: str):
  """Gate cancels an immediate order that filled in part. Waiting for it reads nothing."""
  answer: dict[str, Any] = {
    'id': '7',
    'status': status,
    'amount': Decimal(3),
    'left': Decimal(1),
  }
  api('spot.create_order', Answers(answer))
  reads = api('spot.order', Answers({}))
  response = await spot.place_order(ORDER, confirm=timedelta(seconds=1))
  assert response.filled_qty == Decimal(2) and reads.calls == []


@pytest.mark.parametrize('answer', [{'left': Decimal(0)}, {'amount': Decimal(3)}])
async def test_a_spot_fill_that_gate_leaves_out(
  spot: SpotMarket, api: Api, answer: Any
):
  """It is unknown: neither 0 nor everything, whatever the status says."""
  api('spot.create_order', Answers({'id': '7', 'status': 'closed', **answer}))
  assert (await spot.place_order(ORDER)).filled_qty is None


@pytest.mark.parametrize('answer', [{'left': Decimal(0)}, {'size': Decimal(3)}])
async def test_a_perp_fill_that_gate_leaves_out(
  perp: PerpMarket, api: Api, answer: Any
):
  """Likewise."""
  api('futures.create_order', Answers({'id': 7, 'status': 'finished', **answer}))
  assert (await perp.place_order(ORDER)).filled_qty is None


async def test_waiting_for_the_fill(perp: PerpMarket, api: Api, perp_orders: Answers):
  """An order that rests is read until it ends."""
  row: dict[str, Any] = {
    'id': 7,
    'contract': 'BTC_USDT',
    'price': Decimal(50000),
    'size': Decimal(5),
    'left': Decimal(2),
    'status': 'finished',
  }
  reads = api('futures.order', Answers(row))
  response = await perp.place_order(ORDER, confirm=timedelta(seconds=1))
  assert response.filled_qty == Decimal('0.03')
  assert reads.calls == [{'args': ('7',), 'settle': 'usdt'}]


async def test_replacing(perp: PerpMarket, api: Api, perp_orders: Answers):
  """The old order first, then the new one, once."""
  steps: list[str] = []

  def record(step: str, answer: Any) -> Any:
    """An answer that notes its turn."""

    def reply(*_: Any, **__: Any) -> Any:
      steps.append(step)
      return answer

    return reply

  api('futures.cancel_order', Answers(record('cancel', {})))
  perp_orders.rows = record('place', {'id': 8, 'size': Decimal(5), 'left': Decimal(5)})
  response = await perp.replace_order('7', ORDER, settings=REDUCE)
  assert response.id == '8' and steps == ['cancel', 'place']
  assert sent(perp_orders)['reduce_only'] is True


async def test_replacing_an_order_that_is_gone(
  perp: PerpMarket, api: Api, perp_orders: Answers
):
  """The new one is placed."""
  api('futures.cancel_order', Answers(gate_error('ORDER_NOT_FOUND', status=404)))
  await perp.replace_order('7', ORDER)
  assert len(perp_orders.calls) == 1


async def test_replacing_when_the_cancel_fails(
  perp: PerpMarket, api: Api, perp_orders: Answers
):
  """Both could fill, so nothing is placed."""
  api('futures.cancel_order', Answers(gate_error('CANCEL_FAIL', status=400)))
  with pytest.raises(ApiError):
    await perp.replace_order('7', ORDER)
  assert perp_orders.calls == []


async def test_replacing_with_an_invalid_order(
  spot: SpotMarket, perp: PerpMarket, api: Api
):
  """The old one still rests."""
  markets: list[tuple[Market, Answers]] = [
    (spot, api('spot.cancel_order', Answers({}))),
    (perp, api('futures.cancel_order', Answers({}))),
  ]
  for market, cancels in markets:
    with pytest.raises(ValueError):
      await market.replace_order('7', {**ORDER, 'price': '50000.05'})
    assert cancels.calls == []
