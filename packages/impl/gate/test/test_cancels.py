"""Cancelling, and reading orders."""

from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_gate.core.envelope import error as gate_error
from tribulnation.sdk.core import ApiError, BadRequest, MissingData, OrderNotFound
from tribulnation.sdk.market import PerpMarket, SpotMarket

from .fakes import Answers, Api, Paged

PAIR_ORDER: dict[str, Any] = {
  'id': '7',
  'side': 'sell',
  'type': 'limit',
  'status': 'open',
  'amount': Decimal(3),
  'left': Decimal(1),
  'price': Decimal(50000),
}
CONTRACT_ORDER: dict[str, Any] = {
  'id': 7,
  'contract': 'BTC_USDT',
  'status': 'open',
  'size': Decimal(-3),
  'left': Decimal(-1),
  'price': Decimal(50000),
}


async def test_cancelling_names_one_order(spot: SpotMarket, perp: PerpMarket, api: Api):
  """And on spot its pair."""
  pair = api('spot.cancel_order', Answers({}))
  contract = api('futures.cancel_order', Answers({}))
  await spot.cancel_order('7')
  await perp.cancel_order('7')
  assert pair.calls == [{'args': (), 'order_id': '7', 'currency_pair': 'BTC_USDT'}]
  assert contract.calls == [{'args': ('7',), 'settle': 'usdt'}]


@pytest.mark.parametrize('id', ['', '.', '..'])
async def test_ids_that_would_match_more(spot: SpotMarket, perp: PerpMarket, id: str):
  """In the URL they would name every order. The client is the real one here."""
  for market in (spot, perp):
    with pytest.raises(BadRequest, match='not sent'):
      await market.cancel_order(id)


@pytest.mark.parametrize(
  'label', ['ORDER_NOT_FOUND', 'ORDER_CLOSED', 'ORDER_CANCELLED', 'ORDER_FINISHED']
)
async def test_cancelling_an_order_that_is_gone(
  spot: SpotMarket, perp: PerpMarket, api: Api, label: str
):
  """The SDK's own error."""
  error = gate_error(label, 'why', status=400)
  api('spot.cancel_order', Answers(error))
  api('futures.cancel_order', Answers(error))
  for market in (spot, perp):
    with pytest.raises(OrderNotFound):
      await market.cancel_order('7')


async def test_a_cancel_that_failed(spot: SpotMarket, api: Api):
  """The order may still be open."""
  api('spot.cancel_order', Answers(gate_error('CANCEL_FAIL', 'why', status=400)))
  with pytest.raises(ApiError) as caught:
    await spot.cancel_order('7')
  assert not isinstance(caught.value, OrderNotFound)


async def test_cancelling_all_names_the_market(
  spot: SpotMarket, perp: PerpMarket, api: Api
):
  """Without it, Gate would cancel the orders of every market."""
  pair = api('spot.cancel_orders', Answers([{'id': '7', 'succeeded': True}]))
  contract = api('futures.cancel_orders', Answers([]))
  await spot.cancel_open_orders()
  await perp.cancel_open_orders()
  assert pair.calls == [{'args': (), 'currency_pair': 'BTC_USDT'}]
  assert contract.calls == [{'args': ('usdt',), 'contract': 'BTC_USDT'}]


async def test_cancelling_when_nothing_is_open(
  spot: SpotMarket, perp: PerpMarket, api: Api
):
  """It is no failure, if Gate answers so."""
  error = gate_error('ORDER_NOT_FOUND', 'why', status=404)
  api('spot.cancel_orders', Answers(error))
  api('futures.cancel_orders', Answers(error))
  assert await spot.cancel_open_orders() == await perp.cancel_open_orders() == []


async def test_an_order_that_all_did_not_cancel(spot: SpotMarket, api: Api):
  """Gate answers for each: one that ended meanwhile is no failure, another is."""
  gone: dict[str, Any] = {'id': '1', 'succeeded': False, 'label': 'ORDER_CLOSED'}
  rows = api('spot.cancel_orders', Answers([gone]))
  assert await spot.cancel_open_orders() == [gone]
  refused: dict[str, Any] = {'id': '2', 'succeeded': False, 'label': 'CANCEL_FAIL'}
  for failed in (refused, {'id': '2'}):
    rows.rows = [gone, failed]
    with pytest.raises(ApiError, match='order 2, which may still be open'):
      await spot.cancel_open_orders()


async def test_the_timer(spot: SpotMarket, perp: PerpMarket, api: Api):
  """Of this market alone, in seconds; 0 stops it."""
  pair = api('spot.countdown_cancel_all', Answers({}))
  contract = api('futures.countdown_cancel_all', Answers({}))
  timer = await spot.cancel_all_after(timedelta(seconds=5))
  assert timer.scope == 'market' and timer.deadline is not None
  await perp.cancel_all_after(timedelta(minutes=2))
  assert (await perp.cancel_all_after(timedelta(0))).deadline is None
  assert pair.calls == [{'args': (5,), 'currency_pair': 'BTC_USDT'}]
  named = {'settle': 'usdt', 'contract': 'BTC_USDT'}
  assert contract.calls == [{'args': (120,), **named}, {'args': (0,), **named}]


@pytest.mark.parametrize('seconds', [-5, 0.5, 4, 5.5])
async def test_invalid_timers(spot: SpotMarket, api: Api, seconds: float):
  """0.5 seconds, cut to 0, would stop the timer."""
  calls = api('spot.countdown_cancel_all', Answers({})).calls
  with pytest.raises(BadRequest):
    await spot.cancel_all_after(timedelta(seconds=seconds))
  assert calls == []


async def test_reading_a_spot_order(spot: SpotMarket, api: Api):
  """Signed, with what it filled."""
  reads = api('spot.order', Answers(PAIR_ORDER))
  order = await spot.query_order('7')
  assert order is not None and order.active
  assert (order.qty, order.filled_qty, order.price) == (-3, -2, 50000)
  assert reads.calls == [{'args': (), 'order_id': '7', 'currency_pair': 'BTC_USDT'}]


@pytest.mark.parametrize('left', [-1, 1])
async def test_reading_a_perp_order(perp: PerpMarket, api: Api, left: int):
  """In base units, whichever sign Gate gives to what is left."""
  api('futures.order', Answers({**CONTRACT_ORDER, 'left': Decimal(left)}))
  order = await perp.query_order('7')
  assert order is not None and order.active and order.id == '7'
  assert (order.qty, order.filled_qty) == (Decimal('-0.03'), Decimal('-0.02'))


async def test_a_market_buy_placed_elsewhere(spot: SpotMarket, api: Api):
  """Gate counts it in USDT, so its size is what it bought."""
  row: dict[str, Any] = {
    **PAIR_ORDER,
    'side': 'buy',
    'type': 'market',
    'status': 'closed',
    'amount': Decimal(1000),
    'left': Decimal(0),
    'filled_amount': Decimal('0.02'),
  }
  api('spot.order', Answers(row))
  order = await spot.query_order('7')
  assert order is not None and not order.active
  assert order.qty == order.filled_qty == Decimal('0.02')


async def test_an_order_that_gate_does_not_have(
  spot: SpotMarket, perp: PerpMarket, api: Api
):
  """`None`, also for an order of another contract."""
  error = gate_error('ORDER_NOT_FOUND', 'why', status=404)
  api('spot.order', Answers(error))
  reads = api('futures.order', Answers(error))
  assert await spot.query_order('7') is None
  assert await perp.query_order('7') is None
  reads.rows = {**CONTRACT_ORDER, 'contract': 'ETH_USDT'}
  assert await perp.query_order('7') is None
  reads.rows = gate_error('INTERNAL', 'why', status=500)
  with pytest.raises(ApiError):
    await perp.query_order('7')


@pytest.mark.parametrize('field', ['left', 'status', 'price'])
async def test_orders_with_a_field_missing(
  spot: SpotMarket, perp: PerpMarket, api: Api, field: str
):
  """An order without `left` is not a filled one."""
  pair: Any = {key: value for key, value in PAIR_ORDER.items() if key != field}
  contract: Any = {key: value for key, value in CONTRACT_ORDER.items() if key != field}
  api('spot.order', Answers(pair))
  api('futures.order', Answers(contract))
  for market in (spot, perp):
    with pytest.raises(MissingData) as caught:
      await market.query_order('7')
    assert caught.value.field == field


async def test_open_orders(spot: SpotMarket, perp: PerpMarket, api: Api):
  """Every page, each order once: pages move while orders end."""
  pair = api(
    'spot.orders_paged', Paged([[PAIR_ORDER], [PAIR_ORDER, {**PAIR_ORDER, 'id': '8'}]])
  )
  contract = api('futures.orders_paged', Paged([[CONTRACT_ORDER], [CONTRACT_ORDER]]))
  assert [order.id for order in await spot.open_orders()] == ['7', '8']
  [order] = await perp.open_orders()
  assert (order.id, order.qty) == ('7', Decimal('-0.03'))
  assert pair.calls == [{'args': ('open',), 'currency_pair': 'BTC_USDT', 'limit': 100}]
  assert contract.calls == [
    {'args': ('open',), 'settle': 'usdt', 'contract': 'BTC_USDT', 'limit': 1000}
  ]
