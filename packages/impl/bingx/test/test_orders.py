"""Order requests, refusals, confirmation, pacing, cancellation and lookup."""

import asyncio
from datetime import timedelta
from decimal import Decimal
import re

from typing_extensions import Any, Literal

import httpx
import pytest
from typed_bingx import NetworkError as ClientNetworkError
from typed_bingx.core.envelope import error, unwrap

from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  Context,
  NetworkError,
  OrderNotFound,
  OrderRejected,
  RateLimited,
)
from tribulnation.sdk.market import Order

from .conftest import Clock, Fake, order_row

D = Decimal
LIMIT: Order = {'type': 'LIMIT', 'qty': 1, 'price': 100}
WITH_ID: Order = {**LIMIT, 'client_order_id': 'mine'}
MARKET: Order = {**LIMIT, 'type': 'MARKET'}
GONE = 'order not exist'
FIRST: dict[str, Any] = order_row(side='BUY', price=D(100), origQty=D(1))
"""`WITH_ID` as BingX has it, once it is placed."""


def unwrapped(response: httpx.Response) -> Exception:
  """The exception the client raises for a reply."""
  try:
    unwrap(response)
  except Exception as exc:
    return exc
  raise AssertionError('The reply is not an error')


@pytest.mark.parametrize(
  ('type', 'tif'), [('LIMIT', 'GTC'), ('POST_ONLY', 'PostOnly'), ('MARKET', 'IOC')]
)
async def test_every_type_is_a_limit_order(
  fake: Fake, type: Literal['LIMIT', 'POST_ONLY', 'MARKET'], tif: str
):
  """The type picks the time in force and the sign the side. A resting order has no fill
  yet."""
  response = await fake.btc.place_order({'type': type, 'qty': -0.1, 'price': '50000'})
  assert (response.id, response.filled_qty) == ('5', None)
  request = fake.trade.place_order.await_args.args[0]
  assert fake.trade.place_order.await_count == 1
  assert request == {
    'symbol': 'BTC-USDT',
    'type': 'LIMIT',
    'side': 'SELL',
    'price': D(50000),
    'quantity': D('0.1'),
    'timeInForce': tif,
    'newClientOrderId': request['newClientOrderId'],
  }


@pytest.mark.parametrize(('qty', 'price'), [(1, D('100.12')), (-1, D('100.13'))])
async def test_a_market_price_is_rounded_to_the_stricter_side(
  fake: Fake, qty: int, price: Decimal
):
  """A buy never pays more than asked, a sell never takes less."""
  await fake.btc.place_order({**MARKET, 'qty': qty, 'price': '100.125'})
  assert fake.trade.place_order.await_args.args[0]['price'] == price


@pytest.mark.parametrize(
  'order',
  [
    {**LIMIT, 'price': '100.125'},
    {**LIMIT, 'price': 0},
    {**LIMIT, 'price': -1},
    {**LIMIT, 'qty': 0},
    {**LIMIT, 'qty': '0.00015'},
    {**MARKET, 'qty': '0.00015'},
    {**MARKET, 'price': '0.001'},
  ],
)
async def test_what_bingx_would_cut_is_not_sent(fake: Fake, order: Order):
  """BingX accepts a value off its step as another one. A replace keeps its order."""
  with pytest.raises(ValueError, match='multiples of'):
    await fake.btc.place_order(order)
  with pytest.raises(ValueError, match='multiples of'):
    await fake.btc.replace_order('5', order)
  fake.trade.place_order.assert_not_awaited()
  fake.trade.cancel_order.assert_not_awaited()


@pytest.mark.parametrize('venue', [{'reduce_only': True}, {'post_only': True}])
async def test_settings_send_nothing(fake: Fake, venue: dict[str, bool]):
  """Spot has no position to reduce, and nothing else to set."""
  settings: Any = {'bingx': venue}
  with pytest.raises(ValueError, match='no settings'):
    await fake.btc.place_order(LIMIT, settings=settings)
  with pytest.raises(ValueError, match='no settings'):
    await fake.btc.replace_order('5', LIMIT, settings=settings)
  fake.trade.place_order.assert_not_awaited()
  fake.trade.cancel_order.assert_not_awaited()


async def test_other_venues_settings_are_ignored(fake: Fake):
  """One dict can serve every venue."""
  await fake.btc.place_order(LIMIT, settings={'nado': {'reduce_only': True}})
  fake.trade.place_order.assert_awaited_once()


async def test_client_order_ids_are_sent_unchanged(fake: Fake):
  """A given id is sent. Without one, every order gets a new one, in BingX's form."""
  fake.trade.order_detail.return_value = FIRST
  await fake.btc.place_order(WITH_ID)
  await fake.btc.place_order(LIMIT)
  await fake.btc.place_order({**LIMIT, 'client_order_id': None})
  sent: list[str] = [
    call.args[0]['newClientOrderId'] for call in fake.trade.place_order.await_args_list
  ]
  assert sent[0] == 'mine' and len(set(sent)) == 3
  for id in [*sent[1:], fake.btc.random_client_order_id()]:
    assert re.fullmatch('[0-9a-f]{32}', id)


@pytest.mark.parametrize(
  ('status', 'fill'), [('PENDING', None), ('CANCELED', D('0.3')), ('FILLED', D('0.3'))]
)
async def test_an_order_with_a_client_id_is_read_back(
  fake: Fake, status: str, fill: Decimal | None
):
  """The fill is the one of the order BingX has, not of its reply."""
  fake.trade.place_order.return_value = order_row(status='FILLED', executedQty=D(1))
  row: dict[str, Any] = {**FIRST, 'status': status, 'executedQty': D('0.3')}
  fake.trade.order_detail.return_value = row
  response = await fake.btc.place_order(WITH_ID)
  assert (response.id, response.filled_qty, response.details) == ('5', fill, row)
  fake.trade.order_detail.assert_awaited_once_with(symbol='BTC-USDT', order_id=5)


@pytest.mark.parametrize(
  'other', [{'price': D(99)}, {'origQty': D(2)}, {'side': 'SELL'}]
)
async def test_a_client_id_of_another_order_raises(fake: Fake, other: dict[str, Any]):
  """BingX answered with the first order under the id, and placed nothing."""
  fake.trade.order_detail.return_value = {**FIRST, **other}
  with pytest.raises(BadRequest, match='another order'):
    await fake.btc.place_order(WITH_ID)
  [result] = await fake.btc.place_orders([WITH_ID])
  assert isinstance(result, BadRequest)


@pytest.mark.parametrize(
  'failure', [error(100404, GONE), error(100400, 'refused'), ClientNetworkError('lost')]
)
async def test_an_order_that_cannot_be_read_back(
  fake: Fake, clock: Clock, failure: Exception
):
  """It may rest, so its id is returned, without a fill. `confirm` waits before it asks
  again."""
  fake.trade.place_order.return_value = order_row(status='FILLED', executedQty=D(1))
  fake.trade.order_detail.side_effect = failure
  response = await fake.btc.place_order(WITH_ID, confirm=timedelta(seconds=5))
  assert (response.id, response.filled_qty) == ('5', None)
  assert fake.trade.order_detail.await_count == 1


async def test_a_replace_with_the_client_id_of_the_replaced_order(fake: Fake):
  """BingX answers with the order just cancelled, so nothing was placed."""
  fake.trade.order_detail.return_value = {**FIRST, 'status': 'CANCELED'}
  with pytest.raises(BadRequest, match='order replaced'):
    await fake.btc.replace_order('5', WITH_ID)


@pytest.mark.parametrize(
  'code', [100202, 100400, 100421, 100440, 100441, 100490, 101402]
)
async def test_a_coded_refusal_is_a_rejection(fake: Fake, code: int):
  """Nothing rests, and the order was sent once."""
  fake.trade.place_order.side_effect = error(code, 'refused')
  with pytest.raises(OrderRejected, match='refused'):
    await fake.btc.place_order(LIMIT)
  assert fake.trade.place_order.await_count == 1


@pytest.mark.parametrize(
  ('order', 'code'),
  [(LIMIT, 101400), (WITH_ID, 101400), (WITH_ID, 100400), (WITH_ID, 100421)],
)
async def test_a_client_id_that_may_be_used_is_no_rejection(
  fake: Fake, order: Order, code: int
):
  """The first order under the id may rest."""
  fake.trade.place_order.side_effect = error(code, 'refused')
  with pytest.raises(BadRequest):
    await fake.btc.place_order(order)
  assert fake.trade.place_order.await_count == 1


@pytest.mark.parametrize('code', [101400, 100400, 100202])
async def test_a_refused_retry_is_no_rejection(fake: Fake, clock: Clock, code: int):
  """It sends the same generated id again, and the first order may rest."""
  fake.trade.place_order.side_effect = [
    ClientNetworkError('timeout'),
    error(code, 'refused'),
  ]
  with Context().retried(NetworkError, max_retries=1).use():
    with pytest.raises(BadRequest):
      await fake.btc.place_order(LIMIT)
  first, second = fake.trade.place_order.await_args_list
  assert first == second


async def test_other_refusals_with_a_client_id_are_rejections(fake: Fake):
  """Only the codes that may stand for a repeated id are unclear."""
  fake.trade.place_order.side_effect = error(100202, 'insufficient balance')
  with pytest.raises(OrderRejected):
    await fake.btc.place_order(WITH_ID)


@pytest.mark.parametrize(
  ('failure', 'expected'),
  [
    (unwrapped(httpx.Response(204)), BadRequest),
    (unwrapped(httpx.Response(502, text='<html>bad gateway</html>')), ApiError),
    (unwrapped(httpx.Response(400, text='<html>bad request</html>')), ApiError),
    (error(109400, 'system busy, try again'), ApiError),
    (error(101481, 'clientOrderId is repeated'), ApiError),
    (error(100500, 'internal error'), ApiError),
    (error(999999, 'never seen'), ApiError),
    (error(100410, 'rate limited'), RateLimited),
    (ClientNetworkError('timeout'), NetworkError),
  ],
)
async def test_an_unknown_outcome_is_no_rejection(
  fake: Fake, failure: Exception, expected: type[Exception]
):
  """It keeps its own class, and the order is never sent again."""
  fake.trade.place_order.side_effect = failure
  with pytest.raises(expected) as caught:
    await fake.btc.place_order(LIMIT)
  assert type(caught.value) is expected
  assert fake.trade.place_order.await_count == 1


@pytest.mark.parametrize('status', ['FILLED', 'CANCELED', 'FAILED'])
async def test_a_reply_already_done_reports_its_fill(fake: Fake, status: str):
  """Nothing is read, whatever `confirm` is. `FAILED` without a code is no rejection."""
  fake.trade.place_order.return_value = order_row(status=status, executedQty=D('0.1'))
  response = await fake.btc.place_order(MARKET, confirm=timedelta(seconds=5))
  assert response.filled_qty == D('0.1')
  fake.trade.order_detail.assert_not_awaited()


async def test_confirm_reads_until_the_order_is_done(fake: Fake, clock: Clock):
  """The fill is unsigned."""
  reads = 0

  async def order_detail(**request: Any) -> dict[str, Any]:
    """Open twice, then cancelled with a part filled."""
    nonlocal reads
    reads += 1
    if reads < 3:
      return order_row(status='PARTIALLY_FILLED', executedQty=D('0.05'))
    else:
      return order_row(status='CANCELED', executedQty=D('0.1'))

  fake.trade.order_detail.side_effect = order_detail
  response = await fake.btc.place_order(
    {**MARKET, 'qty': '-0.2'}, confirm=timedelta(seconds=30)
  )
  assert response.filled_qty == D('0.1')
  assert reads == 3


@pytest.mark.parametrize(('done', 'confirm'), [(0.2, 1), (0.9, 1), (1.6, 2)])
async def test_confirm_sees_an_order_done_in_time(
  fake: Fake, clock: Clock, done: float, confirm: int
):
  """The last read is at the deadline, however recent the one before."""

  async def order_detail(**request: Any) -> dict[str, Any]:
    """Filled after `done` seconds."""
    return order_row(status='FILLED' if clock.now >= done else 'PENDING')

  fake.trade.order_detail.side_effect = order_detail
  response = await fake.btc.place_order(MARKET, confirm=timedelta(seconds=confirm))
  assert response.filled_qty == 0


@pytest.mark.parametrize(
  'failure', [error(100404, GONE), error(100410, 'rate limited')]
)
async def test_confirm_does_not_insist(fake: Fake, clock: Clock, failure: Exception):
  """A missing order, or a failed read, is asked for again only after 10 seconds, and
  proves nothing."""
  fake.trade.order_detail.side_effect = failure
  response = await fake.btc.place_order(MARKET, confirm=timedelta(seconds=25))
  assert (response.id, response.filled_qty) == ('5', None)
  assert fake.trade.order_detail.await_count == 3
  assert 25 <= clock.now < 27


async def test_a_missing_order_may_come_back(fake: Fake, clock: Clock):
  """The next read can still find its fill."""
  fake.trade.order_detail.side_effect = [
    error(100404, GONE),
    order_row(status='CANCELED', executedQty=D('0.1')),
  ]
  response = await fake.btc.place_order(MARKET, confirm=timedelta(seconds=30))
  assert response.filled_qty == D('0.1')


class Sent:
  """Records when each call went out, to count them per second."""

  def __init__(self, clock: Clock, answer: dict[str, Any] | None = None):
    self.clock = clock
    self.answer = answer
    self.times: list[float] = []

  async def send(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """Answer after 50 ms; without an answer, with a new resting order."""
    self.times.append(self.clock.now)
    id = kwargs.get('order_id', len(self.times))
    await asyncio.sleep(0.05)
    return self.answer or {**FIRST, 'orderId': id}

  @property
  def busiest(self) -> int:
    """The most calls sent within any second."""
    return max(sum(t <= u < t + 1 for u in self.times) for t in self.times)


async def test_a_batch_places_ten_a_second(fake: Fake, clock: Clock):
  """One too many would block placing. A bad order takes no other down, and the results
  keep the order of the batch."""
  sent = Sent(clock, order_row())
  fake.trade.place_order.side_effect = sent.send
  results = await fake.btc.place_orders([{**LIMIT, 'price': '0.001'}, *[LIMIT] * 24])
  assert isinstance(results[0], ValueError)
  assert all(not isinstance(result, Exception) for result in results[1:])
  assert (len(sent.times), sent.busiest) == (24, 10)


async def test_a_confirmed_batch_reads_ten_a_second(fake: Fake, clock: Clock):
  """Every order is placed first, then confirmed; one that failed keeps its error."""
  placed, read = Sent(clock), Sent(clock)
  fake.trade.place_order.side_effect = placed.send
  fake.trade.order_detail.side_effect = read.send
  results = await fake.btc.place_orders(
    [*[LIMIT] * 14, {**LIMIT, 'qty': 0}], confirm=timedelta(seconds=3)
  )
  assert isinstance(results[14], ValueError) and len(results) == 15
  assert max(placed.times) < min(read.times)
  assert (placed.busiest, read.busiest) == (10, 10)


async def test_a_large_batch_is_confirmed_together(fake: Fake, clock: Clock):
  """The orders take turns, so each is read, and all wait for `confirm` once."""
  placed, read = Sent(clock), Sent(clock)
  fake.trade.place_order.side_effect = placed.send
  fake.trade.order_detail.side_effect = read.send
  await fake.btc.place_orders([LIMIT] * 50, confirm=timedelta(seconds=6))
  ids = {call.kwargs['order_id'] for call in fake.trade.order_detail.await_args_list}
  assert ids == {*range(1, 51)}
  assert read.busiest == 10
  assert clock.now - max(placed.times) < 6.2


async def test_a_batch_already_done_is_not_confirmed(fake: Fake, clock: Clock):
  """No read and no wait."""
  fake.trade.place_order.return_value = order_row(status='FILLED')
  await fake.btc.place_orders([MARKET] * 50, confirm=timedelta(seconds=5))
  fake.trade.order_detail.assert_not_awaited()
  assert clock.now == pytest.approx(4)


async def test_a_batch_with_client_ids_reads_ten_a_second(fake: Fake, clock: Clock):
  """Reading back and confirming share the limit."""
  placed, read = Sent(clock), Sent(clock)
  fake.trade.place_order.side_effect = placed.send
  fake.trade.order_detail.side_effect = read.send
  results = await fake.btc.place_orders([WITH_ID] * 20, confirm=timedelta(seconds=3))
  assert all(not isinstance(result, Exception) for result in results)
  assert len(read.times) > 20 and read.busiest == 10


async def test_a_batch_cancels_five_a_second(fake: Fake, clock: Clock):
  """Every order is tried, one request each, before the first error is raised."""
  sent = Sent(clock, order_row(status='CANCELED'))

  async def cancel_order(*, symbol: str, order_id: int) -> dict[str, Any]:
    """The third order is gone."""
    row = await sent.send()
    if order_id == 3:
      raise error(100400, 'the order is FILLED or CANCELLED already before')
    return row

  fake.trade.cancel_order.side_effect = cancel_order
  ids = [str(i) for i in range(12)]
  with pytest.raises(OrderNotFound):
    await fake.btc.cancel_orders(ids)
  assert [c.kwargs['order_id'] for c in fake.trade.cancel_order.await_args_list] == [
    *range(12)
  ]
  assert sent.busiest == 5


async def test_an_order_that_is_gone_hides_no_other_error(fake: Fake):
  """After the other error an order may still rest."""
  gone = error(100400, 'the order is FILLED or CANCELLED already before')
  fake.trade.cancel_order.side_effect = [gone, ClientNetworkError('timeout')]
  with pytest.raises(NetworkError):
    await fake.btc.cancel_orders(['1', '2'])


async def test_a_batch_replaces_five_a_second(fake: Fake, clock: Clock):
  """Each cancels, then places."""
  sent = Sent(clock, order_row(status='CANCELED'))
  fake.trade.cancel_order.side_effect = sent.send
  results = await fake.btc.replace_orders([(str(i), LIMIT) for i in range(10, 17)])
  assert len(results) == 7 and fake.trade.place_order.await_count == 7
  assert sent.busiest == 5


async def test_an_empty_batch_sends_nothing(fake: Fake):
  """No order, no request."""
  assert await fake.btc.place_orders([]) == []
  assert await fake.btc.cancel_orders([]) == []


@pytest.mark.parametrize(
  ('code', 'message'),
  [
    (100400, 'the order is FILLED or CANCELLED already before, or it doesnt exist'),
    (100421, 'the order is not exist or cancelled or filled before'),
  ],
)
async def test_cancelling_an_order_that_is_gone(fake: Fake, code: int, message: str):
  """The codes mean other things too, so the wording decides. A replace then places."""
  fake.trade.cancel_order.side_effect = error(code, message)
  with pytest.raises(OrderNotFound):
    await fake.btc.cancel_order('5')
  assert (await fake.btc.replace_order('4', LIMIT)).id == '5'
  fake.trade.cancel_order.side_effect = error(code, 'timestamp is invalid')
  with pytest.raises(BadRequest):
    await fake.btc.cancel_order('5')


async def test_a_replace_never_places_after_an_unclear_cancel(fake: Fake):
  """Both orders could rest."""
  fake.trade.cancel_order.side_effect = ClientNetworkError('timeout')
  with pytest.raises(NetworkError):
    await fake.btc.replace_order('5', LIMIT)
  fake.trade.place_order.assert_not_awaited()


async def test_cancel_open_orders_names_the_pair(fake: Fake):
  """Without it BingX cancels the orders of the whole account."""
  await fake.btc.cancel_open_orders()
  fake.trade.cancel_all_orders.assert_awaited_once_with('BTC-USDT')


async def test_cancel_all_after(fake: Fake):
  """The timer is the account's, and zero disarms it."""
  fake.trade.cancel_all_after.return_value = {'triggerTime': 1, 'status': 'ACTIVATED'}
  timer = await fake.btc.cancel_all_after(timedelta(seconds=30))
  assert timer.scope == 'account' and timer.deadline is not None
  fake.trade.cancel_all_after.assert_awaited_once_with('ACTIVATE', time_out=30)
  fake.trade.cancel_all_after.return_value = {'triggerTime': 0, 'status': 'CLOSED'}
  assert (await fake.btc.cancel_all_after(timedelta(0))).deadline is None
  assert fake.trade.cancel_all_after.await_args.args == ('CLOSE',)


@pytest.mark.parametrize('seconds', [-1, 9, 10.5, 121])
async def test_timers_bingx_does_not_take(fake: Fake, seconds: float):
  """Refused before any request."""
  with pytest.raises(BadRequest):
    await fake.btc.cancel_all_after(timedelta(seconds=seconds))
  fake.trade.cancel_all_after.assert_not_awaited()


@pytest.mark.parametrize('reply', [{'status': 'FAILED'}, {'status': 'CLOSED'}, {}])
async def test_a_timer_not_confirmed_raises(fake: Fake, reply: dict[str, str]):
  """A timer that is not running must not look like one."""
  fake.trade.cancel_all_after.return_value = {'triggerTime': 1, **reply}
  with pytest.raises(ApiError, match='did not confirm'):
    await fake.btc.cancel_all_after(timedelta(seconds=30))


@pytest.mark.parametrize(
  ('status', 'active'),
  [
    ('NEW', True),
    ('PENDING', True),
    ('PARTIALLY_FILLED', True),
    ('NEVER_SEEN', True),
    ('FILLED', False),
    ('CANCELED', False),
    ('FAILED', False),
  ],
)
async def test_query_order(fake: Fake, status: str, active: bool):
  """Amounts are signed. A status BingX does not document is not taken for done."""
  fake.trade.order_detail.return_value = order_row(status=status, executedQty=D('0.1'))
  state = await fake.btc.query_order('5')
  assert state is not None
  assert (state.id, state.price, state.active) == ('5', 50000, active)
  assert (state.qty, state.filled_qty) == (D('-0.2'), D('-0.1'))
  fake.trade.order_detail.assert_awaited_once_with(symbol='BTC-USDT', order_id=5)


async def test_an_unknown_order_is_none(fake: Fake):
  """Any other refusal raises."""
  fake.trade.order_detail.side_effect = error(100404, GONE)
  assert await fake.btc.query_order('5') is None
  fake.trade.order_detail.side_effect = error(100400, 'bad parameter')
  with pytest.raises(BadRequest):
    await fake.btc.query_order('5')


async def test_open_orders_are_limit_orders(fake: Fake):
  """Stop and trigger orders have no place in an `OrderState`."""
  fake.trade.open_orders.return_value = {
    'orders': [order_row(5, side='BUY'), order_row(6, type='TRIGGER_LIMIT')]
  }
  orders = await fake.btc.open_orders()
  assert [(o.id, o.qty, o.active) for o in orders] == [('5', D('0.2'), True)]
  fake.trade.open_orders.assert_awaited_once_with('BTC-USDT')
