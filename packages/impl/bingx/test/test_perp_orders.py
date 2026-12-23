"""Perpetual orders: modes, requests, refusals, read-backs, lookup and cancellation."""

import asyncio
from datetime import timedelta
from decimal import Decimal

from typing_extensions import Any, Literal

import pytest
from typed_bingx import NetworkError as ClientNetworkError
from typed_bingx.core.envelope import error

from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  Context,
  NetworkError,
  NotSupported,
  OrderNotFound,
  OrderRejected,
  PositionLimitExceeded,
)
from tribulnation.sdk.market import Order, Settings

from .conftest import Clock, Fake, perp_order_row

D = Decimal
LIMIT: Order = {'type': 'LIMIT', 'qty': 1, 'price': 100}
WITH_ID: Order = {**LIMIT, 'client_order_id': 'mine'}
REDUCE: Settings = {'bingx': {'reduce_only': True}}
GONE = 'order not exist'


def found(**overrides: Any) -> dict[str, Any]:
  """A reply with one order, `WITH_ID` as BingX has it unless told otherwise."""
  return {'order': perp_order_row(**overrides)}


async def test_hedge_mode_sends_nothing(fake: Fake):
  """An order there must also name its position. A replace keeps its order; cancels and
  reads work."""
  fake.swap_trade.position_mode.return_value = {'dualSidePosition': True}
  with pytest.raises(NotImplementedError, match='one-way mode'):
    await fake.perp.place_order(LIMIT)
  with pytest.raises(NotImplementedError, match='one-way mode'):
    await fake.perp.replace_order('5', LIMIT)
  [result] = await fake.perp.place_orders([LIMIT])
  assert isinstance(result, NotImplementedError)
  fake.swap_trade.place_order.assert_not_awaited()
  fake.swap_trade.cancel_order.assert_not_awaited()
  await fake.perp.cancel_order('5')
  assert await fake.perp.query_order('5') is not None


async def test_the_position_mode_is_read_once_a_minute(fake: Fake, clock: Clock):
  """BingX allows 2 reads a second, and a switch is followed."""
  await fake.perp.place_orders([LIMIT] * 5)
  await fake.perp_usdc.place_order(LIMIT)
  assert fake.swap_trade.position_mode.await_count == 1
  fake.swap_trade.position_mode.return_value = {'dualSidePosition': True}
  clock.now += 60
  with pytest.raises(NotImplementedError, match='one-way mode'):
    await fake.perp.place_order(LIMIT)
  assert fake.swap_trade.place_order.await_count == 6


@pytest.mark.parametrize(
  ('type', 'tif'), [('LIMIT', 'GTC'), ('POST_ONLY', 'PostOnly'), ('MARKET', 'IOC')]
)
async def test_every_type_is_a_limit_order(
  fake: Fake, type: Literal['LIMIT', 'POST_ONLY', 'MARKET'], tif: str
):
  """In one-way mode the sign alone picks the side."""
  response = await fake.perp.place_order({'type': type, 'qty': -0.1, 'price': '50000'})
  assert (response.id, response.filled_qty) == ('5', None)
  request = fake.swap_trade.place_order.await_args.args[0]
  assert request == {
    'symbol': 'BTC-USDT',
    'type': 'LIMIT',
    'side': 'SELL',
    'positionSide': 'BOTH',
    'price': D(50000),
    'quantity': D('0.1'),
    'timeInForce': tif,
    'clientOrderId': request['clientOrderId'],
  }
  fake.swap_trade.order_detail.assert_not_awaited()


async def test_reduce_only_is_sent(fake: Fake):
  """Only when it is asked for."""
  await fake.perp.place_order(LIMIT, settings=REDUCE)
  assert fake.swap_trade.place_order.await_args.args[0]['reduceOnly'] is True
  await fake.perp.place_order(LIMIT, settings={'bingx': {'reduce_only': False}})
  assert 'reduceOnly' not in fake.swap_trade.place_order.await_args.args[0]


@pytest.mark.parametrize(
  ('order', 'venue'),
  [
    ({**LIMIT, 'price': '100.12'}, {}),
    ({**LIMIT, 'qty': '0.00015'}, {}),
    ({**LIMIT, 'client_order_id': 'Mine'}, {}),
    (LIMIT, {'post_only': True}),
    (LIMIT, {'reduce_only': 'yes'}),
  ],
)
async def test_what_bingx_would_change_is_not_sent(
  fake: Fake, order: Order, venue: dict[str, Any]
):
  """It cuts a value off its step and writes ids in lower case."""
  settings: Any = {'bingx': venue}
  with pytest.raises(ValueError):
    await fake.perp.place_order(order, settings=settings)
  with pytest.raises(ValueError):
    await fake.perp.replace_order('5', order, settings=settings)
  fake.swap_trade.place_order.assert_not_awaited()
  fake.swap_trade.cancel_order.assert_not_awaited()


async def test_a_reply_already_done_reports_its_fill(fake: Fake):
  """With an id of the SDK's own the reply can be trusted."""
  fake.swap_trade.place_order.return_value = found(status='FILLED', executedQty=D(1))
  assert (await fake.perp.place_order(LIMIT)).filled_qty == 1
  fake.swap_trade.order_detail.assert_not_awaited()


async def test_an_order_with_a_client_id_is_read_back(fake: Fake):
  """The fill and the details are those BingX has, not of its reply."""
  fake.swap_trade.place_order.return_value = found(status='FILLED', executedQty=D(1))
  row = perp_order_row(status='CANCELLED', executedQty=D('0.3'))
  fake.swap_trade.order_detail.return_value = {'order': row}
  response = await fake.perp.place_order(WITH_ID)
  assert (response.id, response.filled_qty, response.details) == ('5', D('0.3'), row)


@pytest.mark.parametrize(
  ('order', 'settings', 'other'),
  [
    (WITH_ID, {}, {'price': D(99)}),
    (WITH_ID, {}, {'origQty': D(2)}),
    (WITH_ID, {}, {'side': 'SELL'}),
    (WITH_ID, {}, {'reduceOnly': True}),
    (WITH_ID, {}, {'postOnly': True}),
    (WITH_ID, REDUCE, {}),
    ({**WITH_ID, 'type': 'POST_ONLY'}, {}, {}),
  ],
)
async def test_a_client_id_of_another_order_raises(
  fake: Fake, order: Order, settings: Settings, other: dict[str, Any]
):
  """BingX answered with the first order under the id, and placed nothing."""
  fake.swap_trade.order_detail.return_value = found(**other)
  with pytest.raises(BadRequest, match='another order'):
    await fake.perp.place_order(order, settings=settings)


async def test_a_batch_with_one_client_id_twice(fake: Fake):
  """BingX answers both with the first order. Each is compared with its own request."""
  results = await fake.perp.place_orders([WITH_ID, {**WITH_ID, 'price': 99}])
  assert not isinstance(results[0], Exception)
  assert isinstance(results[1], BadRequest)


async def test_missing_flags_are_off(fake: Fake):
  """BingX may leave them out."""
  row = perp_order_row()
  del row['reduceOnly'], row['postOnly']
  fake.swap_trade.order_detail.return_value = {'order': row}
  assert (await fake.perp.place_order(WITH_ID)).id == '5'
  with pytest.raises(BadRequest, match='another order'):
    await fake.perp.place_order(WITH_ID, settings=REDUCE)


async def test_confirm_compares_too(fake: Fake, clock: Clock):
  """The first read found nothing; a later one finds another order. In a batch it takes no
  other order down."""
  other = found(status='CANCELLED', price=D(99))
  fake.swap_trade.order_detail.side_effect = [error(109421, GONE), other]
  with pytest.raises(BadRequest, match='another order'):
    await fake.perp.place_order(WITH_ID, confirm=timedelta(seconds=15))
  clock.now += 100
  fake.swap_trade.place_order.side_effect = [found(id=5), found(id=6)]

  async def order_detail(*, symbol: str, order_id: int) -> dict[str, Any]:
    """The first order is missing for a while and then another one."""
    if order_id == 6:
      return found(id=6, status='FILLED', executedQty=D(1))
    elif fake.swap_trade.order_detail.await_count == 1:
      raise error(109421, GONE)
    else:
      return other

  fake.swap_trade.order_detail.reset_mock()
  fake.swap_trade.order_detail.side_effect = order_detail
  bad, good = await fake.perp.place_orders(
    [WITH_ID, LIMIT], confirm=timedelta(seconds=15)
  )
  assert isinstance(bad, BadRequest)
  assert not isinstance(good, Exception) and good.filled_qty == 1


@pytest.mark.parametrize('order', [LIMIT, WITH_ID])
async def test_lookups_stop_after_missing_orders(
  fake: Fake, clock: Clock, order: Order
):
  """More than 20 in 8 minutes block every lookup of the account, and those in flight may
  miss too. An order not read has no fill, and with a caller's id no details."""

  async def order_detail(**request: Any) -> dict[str, Any]:
    """Missing, after 100 ms."""
    await asyncio.sleep(0.1)
    raise error(109421, GONE)

  fake.swap_trade.place_order.side_effect = [found(orderId=i) for i in range(52)]
  fake.swap_trade.order_detail.side_effect = order_detail
  confirm = timedelta(seconds=30)
  first, second = await asyncio.gather(
    fake.perp.place_orders([order] * 25, confirm=confirm),
    fake.perp_usdc.place_orders([order] * 25, confirm=confirm),
  )
  for result in [*first, *second]:
    assert not isinstance(result, Exception)
    assert result.filled_qty is None
    assert (result.details is None) == (order is WITH_ID)
  sent = fake.swap_trade.order_detail.await_count
  assert 10 <= sent < 20
  await fake.perp.place_order(order, confirm=confirm)
  assert fake.swap_trade.order_detail.await_count == sent
  clock.now += 8 * 60
  await fake.perp.place_order(order, confirm=timedelta(seconds=1))
  assert fake.swap_trade.order_detail.await_count == sent + 1


async def test_missing_orders_of_query_order_count(fake: Fake, clock: Clock):
  """It is always sent, and leaves fewer to placement calls."""
  fake.swap_trade.order_detail.side_effect = error(109421, GONE)
  for _ in range(12):
    assert await fake.perp.query_order('5') is None
  await fake.perp_usdc.place_order(WITH_ID)
  assert fake.swap_trade.order_detail.await_count == 12


@pytest.mark.parametrize('count', [10, 20, 50])
async def test_a_batch_of_partly_filled_orders(fake: Fake, clock: Clock, count: int):
  """A second for every 10 orders and one more is enough: those of a contract share the
  reads of its open orders."""
  ids = iter(range(1, count + 1))

  async def place_order(request: object) -> dict[str, Any]:
    """A new order."""
    return found(orderId=next(ids))

  async def order_detail(*, symbol: str, order_id: int) -> dict[str, Any]:
    """Partly filled, after 50 to 130 ms."""
    await asyncio.sleep(0.05 + order_id % 5 * 0.02)
    return found(orderId=order_id, status='PARTIALLYFILLED', executedQty=D('0.3'))

  async def open_orders(symbol: str, *, type: str) -> dict[str, Any]:
    """None: the rest of every order was cancelled."""
    await asyncio.sleep(0.1)
    return {'orders': []}

  fake.swap_trade.place_order.side_effect = place_order
  fake.swap_trade.order_detail.side_effect = order_detail
  fake.swap_trade.open_orders.side_effect = open_orders
  order: Order = {**LIMIT, 'type': 'MARKET'}
  results = await fake.perp.place_orders(
    [order] * count, confirm=timedelta(seconds=count // 10 + 1)
  )
  assert [getattr(result, 'filled_qty', None) for result in results] == [
    D('0.3')
  ] * count


async def test_open_orders_already_sent_are_not_shared(fake: Fake, clock: Clock):
  """They may miss an order placed since, which would look done."""
  partly = perp_order_row(status='PARTIALLYFILLED', executedQty=D('0.3'))
  fake.swap_trade.order_detail.return_value = {'order': partly}
  resting: list[dict[str, Any]] = []

  async def open_orders(symbol: str, *, type: str) -> dict[str, Any]:
    """The orders as the request arrives."""
    rows = list(resting)
    await asyncio.sleep(0.5)
    return {'orders': rows}

  fake.swap_trade.open_orders.side_effect = open_orders
  early = asyncio.create_task(fake.perp.open_orders())
  await asyncio.sleep(0.1)
  resting.append(partly)
  states = await asyncio.gather(*[fake.perp.query_order('5') for _ in range(3)])
  assert all(state is not None and state.active for state in states)
  assert await early == []
  assert fake.swap_trade.open_orders.await_count == 2


@pytest.mark.parametrize('code', [101204, 101215, 109400, 101211])
async def test_a_coded_refusal_is_a_rejection(fake: Fake, code: int):
  """Nothing rests, and the order was sent once."""
  fake.swap_trade.place_order.side_effect = error(code, 'refused')
  with pytest.raises(OrderRejected) as caught:
    await fake.perp.place_order(WITH_ID)
  assert type(caught.value) is OrderRejected
  assert fake.swap_trade.place_order.await_count == 1


@pytest.mark.parametrize('code', [101209, 101429, 110287, 112414])
async def test_position_limits(fake: Fake, code: int):
  """A rejection of its own class."""
  fake.swap_trade.place_order.side_effect = error(code, 'refused')
  with pytest.raises(PositionLimitExceeded):
    await fake.perp.place_order(LIMIT)


@pytest.mark.parametrize(
  ('order', 'failure', 'expected'),
  [
    (LIMIT, error(101400, 'refused'), BadRequest),
    (WITH_ID, error(101400, 'refused'), BadRequest),
    (WITH_ID, error(101400, 'clientOrderId is repeated'), ApiError),
    (LIMIT, error(109500, 'internal error'), ApiError),
    (LIMIT, ClientNetworkError('timeout'), NetworkError),
  ],
)
async def test_a_refusal_is_told_from_an_unknown_outcome(
  fake: Fake, order: Order, failure: Exception, expected: type[Exception]
):
  """101400 can stand for an id used before, whose first order may rest: a generated one
  too, when a retry sends the request again."""
  fake.swap_trade.place_order.side_effect = failure
  with pytest.raises(expected) as caught:
    await fake.perp.place_order(order)
  assert type(caught.value) is expected
  assert fake.swap_trade.place_order.await_count == 1


@pytest.mark.parametrize('code', [101400, 101204, 101209])
async def test_a_refused_retry_is_no_rejection(fake: Fake, clock: Clock, code: int):
  """It sends the same generated id again, and the first order may rest."""
  fake.swap_trade.place_order.side_effect = [
    ClientNetworkError('timeout'),
    error(code, 'refused'),
  ]
  with Context().retried(NetworkError, max_retries=1).use():
    with pytest.raises(BadRequest):
      await fake.perp.place_order(LIMIT)
  first, second = fake.swap_trade.place_order.await_args_list
  assert first == second


@pytest.mark.parametrize(
  ('status', 'active'),
  [
    ('NEW', True),
    ('PENDING', True),
    ('NEVER_SEEN', True),
    ('FILLED', False),
    ('CANCELLED', False),
    ('CANCELED', False),
    ('FAILED', False),
  ],
)
async def test_query_order(fake: Fake, status: str, active: bool):
  """An unknown status is not taken for done."""
  row = found(status=status, side='SELL', executedQty=D('0.1'))
  fake.swap_trade.order_detail.return_value = row
  state = await fake.perp.query_order('5')
  assert state is not None
  assert (state.id, state.price, state.active) == ('5', 100, active)
  assert (state.qty, state.filled_qty) == (-1, D('-0.1'))
  fake.swap_trade.open_orders.assert_not_awaited()


@pytest.mark.parametrize('status', ['PARTIALLYFILLED', 'PARTIALLY_FILLED'])
async def test_a_partly_filled_order(fake: Fake, status: str):
  """BingX keeps the status of one whose rest was cancelled, so the open orders decide. It
  is read again, since it may have filled in between."""
  partly = perp_order_row(status=status, executedQty=D('0.3'))
  fake.swap_trade.order_detail.return_value = {'order': partly}
  fake.swap_trade.open_orders.return_value = {'orders': [partly]}
  state = await fake.perp.query_order('5')
  assert state is not None and state.active
  fake.swap_trade.open_orders.assert_awaited_once_with('BTC-USDT', type='LIMIT')
  fake.swap_trade.open_orders.return_value = {'orders': [perp_order_row(6)]}
  state = await fake.perp.query_order('5')
  assert state is not None and (state.active, state.filled_qty) == (False, D('0.3'))
  filled = found(status='FILLED', executedQty=D(1))
  fake.swap_trade.order_detail.side_effect = [{'order': partly}, filled]
  state = await fake.perp.query_order('5')
  assert state is not None and (state.active, state.filled_qty) == (False, 1)


async def test_an_unknown_order_is_none(fake: Fake):
  """Any other failure raises."""
  fake.swap_trade.order_detail.side_effect = error(109421, GONE)
  assert await fake.perp.query_order('5') is None
  fake.swap_trade.order_detail.side_effect = error(109500, 'internal error')
  with pytest.raises(ApiError):
    await fake.perp.query_order('5')


async def test_open_orders_take_turns(fake: Fake, clock: Clock):
  """They are signed, and read at most 5 times a second."""
  fake.swap_trade.open_orders.return_value = {'orders': [perp_order_row(side='SELL')]}
  [order] = await fake.perp.open_orders()
  assert (order.qty, order.active) == (-1, True)
  await fake.perp_usdc.open_orders()
  await fake.perp.open_orders()
  assert clock.now >= 0.4 - 1e-9


@pytest.mark.parametrize(
  ('code', 'message', 'expected'),
  [
    (109421, 'whatever', OrderNotFound),
    (101425, 'whatever', OrderNotFound),
    (109400, GONE, OrderNotFound),
    (109500, GONE, OrderNotFound),
    (109400, 'bad parameter', BadRequest),
    (109500, 'internal error', ApiError),
    (109201, 'the same cancel within a second', ApiError),
  ],
)
async def test_cancelling_an_order_that_is_gone(
  fake: Fake, code: int, message: str, expected: type[Exception]
):
  """Two of the codes mean other things too, so the wording decides. A batch reports the
  same in a reply that is a success."""
  fake.swap_trade.cancel_order.side_effect = error(code, message)
  with pytest.raises(ApiError) as caught:
    await fake.perp.cancel_order('5')
  assert isinstance(caught.value, OrderNotFound) == (expected is OrderNotFound)
  fake.swap_trade.cancel_orders.return_value = {
    'success': [perp_order_row(6)],
    'failed': [{'orderId': 5, 'errorCode': code, 'errorMessage': message}],
  }
  with pytest.raises(ApiError) as caught:
    await fake.perp.cancel_orders(['5', '6'])
  assert isinstance(caught.value, OrderNotFound) == (expected is OrderNotFound)


async def test_a_batch_cancels_ten_per_request(fake: Fake, clock: Clock):
  """At most 5 requests a second, all tried. An order that is gone hides no other
  error."""
  times: list[float] = []

  async def cancel_orders(symbol: str, *, order_id_list: list[int]) -> dict[str, Any]:
    """The first request misses an order, the last one fails."""
    times.append(clock.now)
    if len(times) == 7:
      raise ClientNetworkError('timeout')
    failed: dict[str, Any] = {'orderId': 0, 'errorCode': 109500, 'errorMessage': GONE}
    return {'success': None, 'failed': [failed] if len(times) == 1 else None}

  fake.swap_trade.cancel_orders.side_effect = cancel_orders
  with pytest.raises(NetworkError):
    await fake.perp.cancel_orders([str(i) for i in range(63)])
  sent = [
    c.kwargs['order_id_list'] for c in fake.swap_trade.cancel_orders.await_args_list
  ]
  assert [id for ids in sent for id in ids] == [*range(63)]
  assert [len(ids) for ids in sent] == [10] * 6 + [3]
  assert [sum(t <= u < t + 1 for u in times) for t in times][0] == 5


async def test_cancel_open_orders(fake: Fake):
  """It names the contract, or BingX would cancel the whole account. An order that filled
  meanwhile is no failure."""
  failed: dict[str, Any] = {'orderId': 5, 'errorCode': 109500, 'errorMessage': GONE}
  fake.swap_trade.cancel_all_orders.return_value = {'success': None, 'failed': [failed]}
  await fake.perp.cancel_open_orders()
  fake.swap_trade.cancel_all_orders.assert_awaited_once_with('BTC-USDT', type='LIMIT')
  failed['errorMessage'] = 'internal error'
  with pytest.raises(ApiError, match='internal error'):
    await fake.perp.cancel_open_orders()


async def test_replace_order(fake: Fake):
  """Cancel, then place; never after an unclear cancel, which could leave both."""
  assert (await fake.perp.replace_order('4', LIMIT)).id == '5'
  fake.swap_trade.cancel_order.assert_awaited_once_with(symbol='BTC-USDT', order_id=4)
  fake.swap_trade.place_order.reset_mock()
  fake.swap_trade.cancel_order.side_effect = ClientNetworkError('timeout')
  with pytest.raises(NetworkError):
    await fake.perp.replace_order('4', LIMIT)
  fake.swap_trade.place_order.assert_not_awaited()


async def test_a_batch_replaces_ten_a_second(fake: Fake, clock: Clock):
  """BingX allows 10 cancels and 10 placements."""
  results = await fake.perp.replace_orders([(str(i), LIMIT) for i in range(10, 25)])
  assert all(not isinstance(result, Exception) for result in results)
  assert clock.now == pytest.approx(1)


async def test_cancel_all_after(fake: Fake, demo: Fake):
  """The account's timer. Demo trading has none."""
  fake.swap_trade.cancel_all_after.return_value = {'status': 'ACTIVATED'}
  timer = await fake.perp.cancel_all_after(timedelta(seconds=30))
  assert timer.scope == 'account'
  fake.swap_trade.cancel_all_after.assert_awaited_once_with('ACTIVATE', time_out=30)
  fake.swap_trade.cancel_all_after.return_value = {'status': 'FAILED'}
  with pytest.raises(ApiError, match='did not confirm'):
    await fake.perp.cancel_all_after(timedelta(seconds=30))
  with pytest.raises(NotSupported):
    await demo.perp.cancel_all_after(timedelta(seconds=30))
  demo.swap_trade.cancel_all_after.assert_not_awaited()
