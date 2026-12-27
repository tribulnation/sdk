"""Placement, refusals, lost answers, cancels and lookups, down to the request bodies."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from typing_extensions import Any

import pytest

from tribulnation.edgex import EdgexMarket
from tribulnation.edgex.market import orders
from tribulnation.edgex.market.exchanges import EdgexPerpExchange
from tribulnation.sdk import Context
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  BadRequest,
  MissingData,
  NetworkError,
  OpenInterestCapped,
  OrderNotFound,
  OrderRejected,
  PositionLimitExceeded,
  RateLimited,
  ValidationError,
)
from tribulnation.sdk.market import Order

from .conftest import KEYS, SAMPLES, SIGNER, Dropped, FakeEdgex, Refused

BUY: Order = {'type': 'LIMIT', 'qty': '0.002', 'price': '46000.1'}
MINE: Order = {**BUY, 'client_order_id': '77'}
REFUSAL = 'ORDER_AVAILABLE_AMOUNT_NOT_ENOUGH'


def order(id: str = '7', **overrides: Any) -> dict[str, Any]:
  """An order row."""
  return {**SAMPLES['order'], 'id': id, **overrides}


def answer_orders(edgex: FakeEdgex, answers: list[Exception | str]):
  """Answer placements in turn: an order id, or a failure."""

  def create(body: dict[str, Any]) -> Any:
    """The next answer."""
    answer = answers.pop(0)
    if isinstance(answer, Exception):
      raise answer
    return {'orderId': answer}

  edgex.answers['createOrder'] = create


@pytest.mark.parametrize(
  ('type', 'time_in_force'),
  [
    ('LIMIT', 'GOOD_TIL_CANCEL'),
    ('POST_ONLY', 'POST_ONLY'),
    ('MARKET', 'IMMEDIATE_OR_CANCEL'),
  ],
)
async def test_every_order_is_a_limit_order_at_its_price(
  edgex: FakeEdgex, account: EdgexPerpExchange, type: Any, time_in_force: str
):
  """`MARKET` keeps the caller's price; accepting an order says nothing of its fill."""
  answer_orders(edgex, ['7'])
  before = datetime.now(timezone.utc)
  response = await account.place_order(
    'BTCUSDC', {'type': type, 'qty': '-0.002', 'price': '46000.1'}
  )
  assert (response.id, response.filled_qty) == ('7', None)
  [body] = edgex.asked('createOrder')
  assert (body['type'], body['timeInForce']) == ('LIMIT', time_in_force)
  assert (body['contractId'], body['accountId']) == ('30000001', '42')
  assert (body['side'], body['size'], body['price']) == ('SELL', '0.002', '46000.1')
  assert body['reduceOnly'] is False
  assert 0 <= int(body['clientOrderId']) < 2**63
  expiry = datetime.fromtimestamp(int(body['expireTime']) / 1000, timezone.utc)
  assert abs(expiry - before - timedelta(days=22)) < timedelta(minutes=1)


async def test_the_callers_id_and_settings_are_sent(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """The client id goes unchanged; `reduce_only` is read from edgeX's key only."""
  answer_orders(edgex, ['7'])
  await account.place_order('BTCUSDC', MINE, settings={'edgex': {'reduce_only': True}})
  [body] = edgex.asked('createOrder')
  assert (body['clientOrderId'], body['reduceOnly']) == ('77', True)


@pytest.mark.parametrize('replace', [False, True], ids=['place', 'replace'])
async def test_a_batch_passes_its_settings_on(
  edgex: FakeEdgex, account: EdgexPerpExchange, replace: bool
):
  """Every order of a `reduce_only` batch only reduces."""
  answer_orders(edgex, ['7', '8'])
  edgex.answers['cancelOrderById'] = lambda body: {
    'cancelResultMap': dict.fromkeys(body['orderIdList'], 'SUCCESS')
  }
  market = await account.market('BTCUSDC')
  if replace:
    await market.replace_orders(
      [('1', BUY), ('2', BUY)], settings={'edgex': {'reduce_only': True}}
    )
  else:
    await market.place_orders([BUY, BUY], settings={'edgex': {'reduce_only': True}})
  assert [body['reduceOnly'] for body in edgex.asked('createOrder')] == [True, True]


async def test_an_unknown_setting_is_refused(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """A misspelled `reduce_only` would open a position. Other venues' settings pass."""
  answer_orders(edgex, ['7'])
  settings: Any = {'edgex': {'reduceonly': True}, 'other': {'anything': 1}}
  with pytest.raises(ValueError, match='reduceonly'):
    await account.place_order('BTCUSDC', MINE, settings=settings)
  assert not edgex.asked('createOrder')
  del settings['edgex']
  await account.place_order('BTCUSDC', MINE, settings=settings)


async def test_generated_ids_are_fresh_decimals(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """`random_client_order_id` has the form `place_order` generates."""
  market = await account.market('BTCUSDC')
  ids = {market.random_client_order_id() for _ in range(50)}
  assert len(ids) == 50 and all(int(id) < 2**63 for id in ids if id is not None)


async def test_floats_are_read_by_their_digits(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """`0.1` and `46000.1` are on the grid although no binary float is."""
  answer_orders(edgex, ['7'])
  await account.place_order('BTCUSDC', {'type': 'LIMIT', 'qty': 0.1, 'price': 46000.1})
  [body] = edgex.asked('createOrder')
  assert (body['size'], body['price']) == ('0.1', '46000.1')


@pytest.mark.parametrize(
  ('change', 'reason'),
  [
    ({'qty': 0}, 'non-zero'),
    ({'price': 0}, 'positive'),
    ({'price': -1}, 'positive'),
    ({'price': '46000.15'}, 'tick'),
    ({'qty': '0.0015'}, 'step'),
  ],
)
async def test_off_grid_orders_are_refused_before_signing(
  edgex: FakeEdgex, account: EdgexPerpExchange, change: dict[str, Any], reason: str
):
  """Nothing is sent."""
  order: Any = {**BUY, **change}
  with pytest.raises(ValueError, match=reason):
    await account.place_order('BTCUSDC', order)
  assert edgex.asked('createOrder') == []


async def test_placing_needs_the_signer_key(edgex: FakeEdgex):
  """An API key alone, or a public client, sends no order."""
  for venue in (EdgexMarket.new(**KEYS), EdgexMarket.new(public=True)):
    async with venue:
      with pytest.raises(AuthError):
        await venue.perp.place_order('BTCUSDC', BUY)
  assert edgex.asked('createOrder') == []


@pytest.mark.parametrize('order', [BUY, MINE], ids=['generated id', 'own id'])
async def test_a_retry_sends_the_identical_order(
  edgex: FakeEdgex, account: EdgexPerpExchange, order: Order
):
  """The id, expiry and signature are the lost attempt's, so edgeX can tell a repeat."""
  answer_orders(edgex, [Dropped(), Refused('X', 503), '7'])
  with Context().retried(NetworkError, ApiError, max_retries=2, base_delay=0).use():
    assert (await account.place_order('BTCUSDC', order)).id == '7'
  first, second, third = edgex.asked('createOrder')
  assert first == second == third


@pytest.mark.parametrize(
  ('code', 'error'),
  [
    (REFUSAL, OrderRejected),
    ('INVALID_PARAMETER', OrderRejected),
    ('ORDER_LIMIT_PRICE_EXCEED_MAX_BUY_PRICE', OrderRejected),
    ('ORDER_LIMIT_PRICE_BELOW_MIN_SELL_PRICE', OrderRejected),
    ('ORDER_POSSIBLE_LEAD_TO_ACCOUNT_LIQUIDATED', OrderRejected),
    ('ORDER_LEAD_TO_POSITION_EXCEED_MAX_SIZE', PositionLimitExceeded),
    ('ORDER_LEAD_TO_POSITION_EXCEED_MAX_SIZE_FOR_LEVERAGE', PositionLimitExceeded),
    ('ORDER_OPEN_INTEREST_LIMIT_EXCEED', OpenInterestCapped),
    ('ORDER_IDEMPOTENT_DATA_CONFLICT', BadRequest),
    ('ALREADY_EXISTS', BadRequest),
    ('SOMETHING_NEW', BadRequest),
  ],
)
@pytest.mark.parametrize('status', [200, 400])
async def test_only_known_refusals_are_definitive(
  edgex: FakeEdgex,
  account: EdgexPerpExchange,
  code: str,
  error: type[Exception],
  status: int,
):
  """Any other code leaves open whether an order rests."""
  answer_orders(edgex, [Refused(code, status)])
  with pytest.raises(ApiError) as refused:
    await account.place_order('BTCUSDC', MINE)
  assert type(refused.value) is error


async def test_a_refusal_after_a_lost_answer_in_one_call(
  edgex: FakeEdgex, account: EdgexPerpExchange, caplog: pytest.LogCaptureFixture
):
  """The retry is refused, but the lost attempt may rest: not `OrderRejected`."""
  answer_orders(edgex, [Dropped(), Refused(REFUSAL)])
  with caplog.at_level(logging.WARNING):
    with Context().retried(NetworkError, max_retries=1, base_delay=0).use():
      with pytest.raises(BadRequest) as refused:
        await account.place_order('BTCUSDC', BUY)
  [first, _] = edgex.asked('createOrder')
  assert first['clientOrderId'] in caplog.text
  earlier = f'an earlier order with client id {first["clientOrderId"]} may rest'
  assert earlier in str(refused.value)


async def test_a_refusal_after_an_unknown_code_in_one_call(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """A code not known to be final leaves the first attempt in doubt too."""
  sent: set[str] = set()

  def create(body: dict[str, Any]) -> Any:
    """Refuse each id's first attempt with the unknown code, and its next for good."""
    known = body['clientOrderId'] in sent
    sent.add(body['clientOrderId'])
    raise Refused(REFUSAL if known else 'SOMETHING_NEW')

  edgex.answers['createOrder'] = create
  with Context().retried(BadRequest, max_retries=1, base_delay=0).use():
    with pytest.raises(BadRequest, match='may rest'):
      await account.place_order('BTCUSDC', BUY)


@pytest.mark.parametrize(
  ('lost', 'error'),
  [
    (Dropped(), NetworkError),
    (Refused('INTERNAL', 500), ApiError),
    (Refused('SLOW', 429), RateLimited),
    (Refused('CREATE_ORDER_RATE_LIMIT_EXCEED', 200), RateLimited),
    (Refused('GATEWAY_INTERNAL_ERROR', 200), BadRequest),
    (Refused(None, 408), ApiError),
    (Refused(None, 409), ApiError),
  ],
)
async def test_a_refusal_after_an_uncertain_answer_in_a_second_call(
  edgex: FakeEdgex, account: EdgexPerpExchange, lost: Exception, error: type[Exception]
):
  """The client remembers the id in doubt, and only that one."""
  answer_orders(edgex, [lost, Refused(REFUSAL), Refused(REFUSAL)])
  with pytest.raises(error) as first:
    await account.place_order('BTCUSDC', MINE)
  assert type(first.value) is error
  with pytest.raises(BadRequest, match='an earlier order with client id 77 may rest'):
    await account.place_order('BTCUSDC', MINE)
  with pytest.raises(OrderRejected):
    await account.place_order('BTCUSDC', {**MINE, 'client_order_id': '78'})


async def test_a_refusal_of_an_accepted_id(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """The accepted order may rest, however often its repeat is refused. A new client
  remembers nothing."""
  answer_orders(edgex, ['7', *(Refused(REFUSAL) for _ in range(3))])
  await account.place_order('BTCUSDC', MINE)
  for _ in range(2):
    with pytest.raises(BadRequest):
      await account.place_order('BTCUSDC', MINE)
  async with EdgexMarket.new(**KEYS, signer_private_key=SIGNER) as restarted:
    with pytest.raises(OrderRejected):
      await restarted.perp.place_order('BTCUSDC', MINE)


async def test_a_refusal_of_an_id_sent_twice_at_once(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """The other order of the batch may rest, then and later."""
  market = await account.market('BTCUSDC')
  answer_orders(edgex, [Refused(REFUSAL), '7', Refused(REFUSAL)])
  results = await market.place_orders([MINE, MINE])
  [refused] = [result for result in results if isinstance(result, Exception)]
  assert 'an earlier order with client id 77 may rest' in str(refused)
  with pytest.raises(BadRequest, match='an earlier order with client id 77 may rest'):
    await market.place_order(MINE)


async def test_an_id_refused_for_good_can_be_refused_again(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """Nothing ever rested under it."""
  answer_orders(edgex, [Refused(REFUSAL), Refused(REFUSAL)])
  for _ in range(2):
    with pytest.raises(OrderRejected):
      await account.place_order('BTCUSDC', MINE)


async def test_only_the_last_ids_given_are_remembered(
  edgex: FakeEdgex, account: EdgexPerpExchange, monkeypatch: pytest.MonkeyPatch
):
  """The oldest is forgotten first; generated ids take no room."""
  monkeypatch.setattr(orders, 'REMEMBERED_IDS', 2)
  answer_orders(edgex, ['7', '8', '9', '10', *(Refused(REFUSAL) for _ in range(3))])
  mine: list[Order] = [{**BUY, 'client_order_id': id} for id in ('77', '78', '79')]
  for order in (*mine, BUY):
    await account.place_order('BTCUSDC', order)
  for order in mine[1:]:
    with pytest.raises(BadRequest):
      await account.place_order('BTCUSDC', order)
  with pytest.raises(OrderRejected):
    await account.place_order('BTCUSDC', mine[0])


async def test_an_unreadable_answer_is_a_lost_one(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """edgeX accepted something, so a later refusal of the id is not definitive."""
  edgex.answers['createOrder'] = lambda body: {'unexpected': 1}
  with pytest.raises(ValidationError):
    await account.place_order('BTCUSDC', MINE)
  answer_orders(edgex, [Refused(REFUSAL)])
  with pytest.raises(BadRequest):
    await account.place_order('BTCUSDC', MINE)


async def test_cancelling_a_placement_leaves_it_uncertain(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """A task cancelled while edgeX answers may have placed the order."""
  await account.markets()
  tasks: list[asyncio.Task[Any]] = []

  def interrupt(body: dict[str, Any]) -> Any:
    """Cancel the caller before it gets its answer."""
    tasks[0].cancel()
    raise Dropped

  edgex.answers['createOrder'] = interrupt
  tasks.append(asyncio.create_task(account.place_order('BTCUSDC', MINE)))
  with pytest.raises(asyncio.CancelledError):
    await tasks[0]
  answer_orders(edgex, [Refused(REFUSAL)])
  with pytest.raises(BadRequest):
    await account.place_order('BTCUSDC', MINE)


@pytest.mark.parametrize('replace', [False, True], ids=['place', 'replace'])
async def test_cancelling_a_batch_keeps_its_accepted_orders_in_mind(
  edgex: FakeEdgex,
  account: EdgexPerpExchange,
  replace: bool,
):
  """The caller loses the accepted order's answer along with the pending one's."""
  market = await account.market('BTCUSDC')
  batch: list[Order] = [MINE, {**MINE, 'client_order_id': '78'}]
  edgex.answers['cancelOrderById'] = lambda body: {
    'cancelResultMap': dict.fromkeys(body['orderIdList'], 'SUCCESS')
  }

  def create(body: dict[str, Any]) -> Any:
    """Accept the first order; the second waits to be retried."""
    if body['clientOrderId'] == '78':
      raise Dropped
    return {'orderId': '7'}

  edgex.answers['createOrder'] = create
  with Context().retried(NetworkError, max_retries=1, base_delay=60).use():
    with pytest.raises(asyncio.TimeoutError):
      await asyncio.wait_for(
        market.replace_orders([('1', batch[0]), ('2', batch[1])])
        if replace
        else market.place_orders(batch),
        1,
      )
  answer_orders(edgex, [Refused(REFUSAL), Refused(REFUSAL)])
  for order in batch:
    with pytest.raises(BadRequest):
      await market.place_order(order)


@pytest.mark.parametrize(
  ('result', 'error'),
  [
    ('SUCCESS', None),
    ('SUCCESS_ORDER_CANCELED', None),
    ('SUCCESS_ORDER_CANCELING', None),
    ('FAILED_ORDER_NOT_FOUND', OrderNotFound),
    ('FAILED_ORDER_FILLED', OrderNotFound),
    ('FAILED_ORDER_UNKNOWN_STATUS', ApiError),
    (None, ApiError),
  ],
)
async def test_every_cancel_result_is_read(
  edgex: FakeEdgex,
  account: EdgexPerpExchange,
  result: str | None,
  error: type[Exception] | None,
):
  """The request succeeds whatever happened to the order."""
  results = {} if result is None else {'7': result}
  edgex.answers['cancelOrderById'] = lambda body: {'cancelResultMap': results}
  if error is None:
    await account.cancel_order('BTCUSDC', '7')
  else:
    with pytest.raises(ApiError, match='7') as failed:
      await account.cancel_order('BTCUSDC', '7')
    assert type(failed.value) is error
  assert edgex.asked('cancelOrderById') == [{'accountId': '42', 'orderIdList': ['7']}]


async def test_cancel_orders_reads_every_result(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """One request, none for no ids; one order that may rest outweighs those gone."""
  market = await account.market('BTCUSDC')
  await market.cancel_orders([])
  assert edgex.asked('cancelOrderById') == []
  results = {'1': 'SUCCESS', '2': 'FAILED_ORDER_FILLED', '3': 'FAILED_ORDER_NOT_FOUND'}
  edgex.answers['cancelOrderById'] = lambda body: {'cancelResultMap': results}
  with pytest.raises(OrderNotFound):
    await market.cancel_orders(['1', '2', '3'])
  with pytest.raises(ApiError, match="'4'") as failed:
    await market.cancel_orders(['1', '2', '4'])
  assert type(failed.value) is ApiError
  assert [len(b['orderIdList']) for b in edgex.asked('cancelOrderById')] == [3, 3]


async def test_a_refused_cancel_names_one_order_only(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """`ORDER_NOT_FOUND` for the whole request is about its one order; with several it
  does not say which, and the others may rest."""

  def refuse(body: dict[str, Any]) -> Any:
    """Refuse the whole request."""
    raise Refused('ORDER_NOT_FOUND')

  edgex.answers['cancelOrderById'] = refuse
  market = await account.market('BTCUSDC')
  with pytest.raises(OrderNotFound):
    await market.cancel_order('7')
  with pytest.raises(BadRequest):
    await market.cancel_orders(['7', '8'])


async def test_cancel_open_orders_is_limited_to_the_contracts_limit_orders(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """Without both filters edgeX would cancel the whole account. Orders already gone are
  fine; one that may rest is not."""
  results = {'1': 'SUCCESS', '2': 'FAILED_ORDER_FILLED', '3': 'FAILED_ORDER_NOT_FOUND'}
  edgex.answers['cancelAllOrder'] = lambda body: {'cancelResultMap': results}
  await account.cancel_open_orders('BTCUSDC')
  assert edgex.asked('cancelAllOrder') == [
    {
      'accountId': '42',
      'filterContractIdList': ['30000001'],
      'filterOrderTypeList': ['LIMIT'],
    }
  ]
  results['4'] = 'FAILED_ORDER_UNKNOWN_STATUS'
  with pytest.raises(ApiError, match='4'):
    await account.cancel_open_orders('BTCUSDC')


@pytest.mark.parametrize(
  ('code', 'fine'), [('ORDER_NOT_FOUND', True), ('SOMETHING_NEW', False)]
)
async def test_cancel_open_orders_without_any(
  edgex: FakeEdgex, account: EdgexPerpExchange, code: str, fine: bool
):
  """Finding no order is what was asked for."""

  def refuse(body: dict[str, Any]) -> Any:
    """Refuse the whole request."""
    raise Refused(code)

  edgex.answers['cancelAllOrder'] = refuse
  if fine:
    await account.cancel_open_orders('BTCUSDC')
  else:
    with pytest.raises(BadRequest):
      await account.cancel_open_orders('BTCUSDC')


@pytest.mark.parametrize(
  ('result', 'placed'),
  [
    ('SUCCESS', True),
    ('FAILED_ORDER_FILLED', True),
    ('FAILED_ORDER_NOT_FOUND', True),
    ('FAILED_ORDER_UNKNOWN_STATUS', False),
  ],
)
async def test_replace_places_only_once_the_old_order_is_gone(
  edgex: FakeEdgex, account: EdgexPerpExchange, result: str, placed: bool
):
  """An order that may still rest is never joined by its replacement."""
  edgex.answers['cancelOrderById'] = lambda body: {'cancelResultMap': {'7': result}}
  answer_orders(edgex, ['8'])
  if placed:
    assert (await account.replace_order('BTCUSDC', '7', BUY)).id == '8'
  else:
    with pytest.raises(ApiError):
      await account.replace_order('BTCUSDC', '7', BUY)
  assert len(edgex.asked('createOrder')) == placed


@pytest.mark.parametrize(
  ('status', 'active'),
  [
    ('PENDING', True),
    ('OPEN', True),
    ('CANCELING', True),
    ('UNTRIGGERED', True),
    ('FILLED', False),
    ('CANCELED', False),
  ],
)
async def test_query_order(
  edgex: FakeEdgex, account: EdgexPerpExchange, status: str, active: bool
):
  """Sizes are signed by the side."""
  row = order(side='SELL', size='0.003', cumFillSize='0.001', status=status)
  edgex.answers['getOrderById'] = lambda query: [row]
  state = await account.query_order('BTCUSDC', '7')
  assert state is not None and state.active is active
  assert (state.id, state.price) == ('7', D('96260.7'))
  assert (state.qty, state.filled_qty) == (D('-0.003'), D('-0.001'))


async def test_query_order_of_another_contract_or_unknown(
  edgex: FakeEdgex, account: EdgexPerpExchange
):
  """Neither is this market's order."""
  edgex.answers['getOrderById'] = lambda query: []
  assert await account.query_order('BTCUSDC', '7') is None
  edgex.answers['getOrderById'] = lambda query: [order(contractId='30000002')]
  assert await account.query_order('BTCUSDC', '7') is None

  def refuse(query: dict[str, Any]) -> Any:
    """Refuse the lookup."""
    raise Refused('ORDER_NOT_FOUND')

  edgex.answers['getOrderById'] = refuse
  assert await account.query_order('BTCUSDC', '7') is None


@pytest.mark.parametrize('sent', [{}, {'cumFillSize': ''}], ids=['missing', 'empty'])
async def test_an_unsent_fill_is_not_zero(
  edgex: FakeEdgex, account: EdgexPerpExchange, sent: dict[str, str]
):
  """A cancelled order may have filled in part."""
  row = order(status='CANCELED')
  del row['cumFillSize']
  edgex.answers['getOrderById'] = lambda query: [{**row, **sent}]
  with pytest.raises(MissingData) as missing:
    await account.query_order('BTCUSDC', '7')
  assert (missing.value.market_id, missing.value.field) == ('BTCUSDC', 'cumFillSize')


async def test_open_orders(edgex: FakeEdgex, account: EdgexPerpExchange):
  """Every page of the contract's `LIMIT` orders."""
  edgex.answers['getActiveOrderPage'] = lambda query: (
    {'dataList': [order('2')], 'nextPageOffsetData': ''}
    if 'offsetData' in query
    else {'dataList': [order('1')], 'nextPageOffsetData': 'more'}
  )
  assert [o.id for o in await account.open_orders('BTCUSDC')] == ['1', '2']
  assert edgex.asked('getActiveOrderPage')[0] == {
    'accountId': '42',
    'filterContractIdList': '30000001',
    'filterTypeList': 'LIMIT',
    'size': '200',
  }
