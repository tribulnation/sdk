"""Batches: every order gets its own answer."""

from decimal import Decimal

import pytest
from typing_extensions import Any, Mapping, Sequence
from tribulnation.sdk.core import ApiError, OrderRejected, ValidationError
from tribulnation.sdk.market import Order, OrderResponse, PerpMarket

from .trading_fakes import Trading, accepted, codes, item, refused_whole


def orders(count: int) -> list[Order]:
  """Orders with the IDs `c0`, `c1`..."""
  return [
    {'type': 'LIMIT', 'qty': '0.01', 'price': 50000, 'client_order_id': f'c{i}'}
    for i in range(count)
  ]


async def test_each_item_has_its_answer(swap: PerpMarket, trading: Trading):
  """When some fail, and when all do, each for its own reason."""
  trading.replies = [codes('0', '51020', '51149'), codes('51149', '51020')]
  first, second, third = await swap.place_orders(orders(3))
  assert isinstance(first, OrderResponse) and first.id == 'id-c0'
  assert isinstance(second, OrderRejected)
  assert type(third) is ApiError and 'c2' in str(third)
  first, second = await swap.place_orders(orders(2))
  assert type(first) is ApiError and 'c0' in str(first)
  assert isinstance(second, OrderRejected)


async def test_a_refused_request(swap: PerpMarket, trading: Trading):
  """The code holds for every order of it."""
  trading.replies = [refused_whole('51020')]
  results = await swap.place_orders(orders(2))
  assert [type(r) for r in results] == [OrderRejected, OrderRejected]


async def test_21_orders_take_two_requests(swap: PerpMarket, trading: Trading):
  """The second is sent though the outcome of the first is not known."""
  trading.replies = [refused_whole('50004')]
  results = await swap.place_orders(orders(21))
  assert [len(request) for request in trading.placed] == [20, 1]
  assert all(type(r) is ApiError for r in results[:20])
  last = results[20]
  assert isinstance(last, OrderResponse) and last.id == 'id-c20'


async def test_an_invalid_order_is_left_out(swap: PerpMarket, trading: Trading):
  """The others keep their places."""
  batch = orders(3)
  batch[1]['qty'] = Decimal('0.00001')
  first, second, third = await swap.place_orders(batch)
  assert isinstance(first, OrderResponse) and first.id == 'id-c0'
  assert isinstance(second, ValueError)
  assert isinstance(third, OrderResponse) and third.id == 'id-c2'
  assert [o['clOrdId'] for o in trading.placed[0]] == ['c0', 'c2']
  trading.placed.clear()
  assert await swap.place_orders([]) == []
  assert [type(r) for r in await swap.place_orders([batch[1]])] == [ValueError]
  assert trading.placed == []


def answer(rows: Sequence[Any], code: str = '0') -> dict[str, Any]:
  """An envelope around rows."""
  return {'code': code, 'msg': '', 'data': rows}


def swapped(sent: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
  """The answers in another order."""
  return answer([item(o) for o in reversed(sent)])


def short(sent: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
  """An answer less."""
  return answer([item(sent[0])])


def all_failed_short(sent: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
  """An answer less, with the code of a refusal."""
  return answer([item(sent[0], '51020')], '1')


def all_failed_unreadable(sent: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
  """Answers without the field that names the order."""
  return answer([{'sCode': '51020', 'sMsg': 'why'}] * 2, '1')


@pytest.mark.parametrize(
  'reply', [swapped, short, all_failed_short, all_failed_unreadable]
)
async def test_answers_that_do_not_match(
  swap: PerpMarket, trading: Trading, reply: Any
):
  """No answer is given to an order it may not belong to: all are in doubt."""
  trading.replies = [reply]
  results = await swap.place_orders(orders(2))
  assert [type(r) for r in results] == [ValidationError, ValidationError]
  assert 'c0' in str(results[0]) and 'c1' in str(results[1])
  assert all('may exist' in str(r) for r in results)


async def test_replacing(swap: PerpMarket, trading: Trading):
  """The new order is checked first. Then it is sent if the old one is gone, and not if
  the cancel failed."""
  [order] = orders(1)
  with pytest.raises(ValueError):
    await swap.replace_order('1', {**order, 'qty': '0.00001'})
  assert trading.canceled == []
  trading.replies = [codes('51400'), accepted]
  assert (await swap.replace_order('1', order)).id == 'id-c0'
  trading.placed.clear()
  trading.replies = [codes('51410')]
  with pytest.raises(ApiError):
    await swap.replace_order('1', order)
  assert trading.placed == []
  first, second = await swap.replace_orders(
    [('1', order), ('2', {**order, 'qty': '0.00001'})]
  )
  assert isinstance(first, OrderResponse) and isinstance(second, ValueError)
