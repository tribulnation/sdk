"""Order requests, refusals, confirmation, cancellation and lookup."""

from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any

from tribulnation.ondo_perps import OndoPerpsMarket
from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  Context,
  NetworkError,
  OrderNotFound,
  OrderRejected,
  PositionLimitExceeded,
  ValidationError,
)
from tribulnation.sdk.market import Order, Settings

from .conftest import PERP_ORDERS, SPOT_ORDERS, Fake, order_row, result

PERP = 'perp:BTC-USD.P'
SPOT = 'spot:SPY-USDC'
KINDS = [(PERP, PERP_ORDERS), (SPOT, SPOT_ORDERS)]
"""A market of each kind, and the path of its orders."""
LIMIT: Order = {'type': 'LIMIT', 'price': '1400', 'qty': '0.002'}
RETRIED = Context().retried(NetworkError, ApiError, max_retries=3, base_delay=0)
"""A caller's retries."""
REDUCE_ONLY: Settings = {'ondo-perps': {'reduce_only': True}}


@pytest.mark.parametrize(
  'order,sent',
  [
    (LIMIT, {'side': 'buy', 'timeInForce': 'GTC'}),
    ({**LIMIT, 'qty': '-0.002'}, {'side': 'sell', 'timeInForce': 'GTC'}),
    ({**LIMIT, 'type': 'MARKET'}, {'side': 'buy', 'timeInForce': 'IOC'}),
    (
      {**LIMIT, 'type': 'POST_ONLY', 'client_order_id': 'mine'},
      {
        'side': 'buy',
        'timeInForce': 'GTC',
        'postOnly': True,
        'clientOrderId': 'mine',
      },
    ),
  ],
)
@pytest.mark.parametrize('market,path', KINDS)
async def test_order_requests(
  venue: OndoPerpsMarket,
  fake: Fake,
  market: str,
  path: str,
  order: Order,
  sent: dict[str, Any],
):
  """Every order is a limit order at its price, for an unsigned size."""
  fake.replies[f'POST {path}'] = result(order_row())
  response = await (await venue.market(market)).place_order(order)
  assert (response.id, response.filled_qty) == ('A1', 0)
  kind = {'reduceOnly': False} if market == PERP else {}
  body: dict[str, Any] = {
    'type': 'limit',
    'market': market.partition(':')[2],
    'price': '1400',
    'size': '0.002',
    **sent,
    **kind,
  }
  [(written, found)] = fake.writes
  assert written == f'POST {path}'
  assert found == {'clientOrderId': found['clientOrderId'], **body}


async def test_reduce_only(venue: OndoPerpsMarket, fake: Fake):
  """It is sent on a perpetual."""
  fake.replies[f'POST {PERP_ORDERS}'] = result(order_row())
  await (await venue.market(PERP)).place_order(LIMIT, settings=REDUCE_ONLY)
  assert fake.writes[0][1]['reduceOnly'] is True


@pytest.mark.parametrize(
  'market,settings',
  [
    (SPOT, REDUCE_ONLY),
    (PERP, {'ondo-perps': {'reduce_onyl': True}}),
    (PERP, {'ondo-perps': {'reduce_only': 'yes'}}),
    (PERP, {'ondo-perps': True}),
  ],
)
async def test_settings_that_cannot_be_honoured(
  venue: OndoPerpsMarket, fake: Fake, market: str, settings: Any
):
  """They raise before anything is sent, so a replaced order keeps resting."""
  found = await venue.market(market)
  with pytest.raises(ValueError):
    await found.place_order(LIMIT, settings=settings)
  with pytest.raises(ValueError):
    await found.replace_order('A1', LIMIT, settings=settings)
  assert fake.writes == []


async def test_replace_keeps_the_settings(venue: OndoPerpsMarket, fake: Fake):
  """The cancel, then the new order, reduce-only when asked."""
  fake.replies[f'DELETE {PERP_ORDERS}/A1'] = result(order_row(status='canceled'))
  fake.replies[f'POST {PERP_ORDERS}'] = result(order_row('A2'))
  market = await venue.market(PERP)
  response = await market.replace_order('A1', LIMIT, settings=REDUCE_ONLY)
  assert response.id == 'A2'
  assert [path for path, _ in fake.writes] == [
    f'DELETE {PERP_ORDERS}/A1',
    f'POST {PERP_ORDERS}',
  ]
  assert fake.writes[1][1]['reduceOnly'] is True


@pytest.mark.parametrize('market', [PERP, SPOT])
@pytest.mark.parametrize(
  'status,code,raised',
  [
    (400, 'post_only_has_match', OrderRejected),
    (400, 'reduce_only_flipping_position', OrderRejected),
    (400, 'net_position_too_large', PositionLimitExceeded),
    (400, 'clientOrderID_collision', BadRequest),
    (500, 'unknown_outcome', ApiError),
    (502, None, ApiError),
  ],
)
async def test_refusals(
  venue: OndoPerpsMarket,
  fake: Fake,
  market: str,
  status: int,
  code: str | None,
  raised: type[Exception],
):
  """Only an answer that proves nothing rests is an `OrderRejected`. After a client id
  used twice the earlier order may rest."""
  found = await venue.market(market)
  fake.fail(status, code)
  with pytest.raises(ApiError) as caught:
    await found.place_order(LIMIT)
  assert type(caught.value) is raised


@pytest.mark.parametrize('market,path', KINDS)
@pytest.mark.parametrize(
  'given', [{}, {'client_order_id': None}, {'client_order_id': ''}]
)
async def test_every_order_has_an_id(
  venue: OndoPerpsMarket, fake: Fake, market: str, path: str, given: Any
):
  """Another one each time. Ondo Perps would drop an empty one."""
  fake.replies[f'POST {path}'] = result(order_row())
  found = await venue.market(market)
  order: Any = {**LIMIT, **given}
  for _ in range(2):
    await found.place_order(order)
  first, second = (body['clientOrderId'] for _, body in fake.writes)
  assert len(first) == len(second) == 32 and first != second


@pytest.mark.parametrize('market,path', KINDS)
@pytest.mark.parametrize('given', [{}, {'client_order_id': 'mine'}])
async def test_an_order_is_sent_once(
  venue: OndoPerpsMarket, fake: Fake, market: str, path: str, given: Any
):
  """A caller's retries, active inside `place_order`, never repeat the order. The error
  names it."""
  fake.replies[f'POST {path}'] = result(order_row())
  fake.lost.add(f'POST {path}')
  found = await venue.market(market)
  inside: Any = type(found).place_order
  with RETRIED.use(), pytest.raises(NetworkError) as caught:
    await inside.__wrapped__(found, {**LIMIT, **given})
  [(_, body)] = fake.writes
  assert f"query_order('client:{body['clientOrderId']}')" in str(caught.value)
  assert body['clientOrderId'] == given.get('client_order_id', body['clientOrderId'])


@pytest.mark.parametrize('market,path', KINDS)
async def test_a_replacement_is_sent_once(
  venue: OndoPerpsMarket, fake: Fake, market: str, path: str
):
  """Its cancel is repeated, the new order is not."""
  cancel, place = f'DELETE {path}/A1', f'POST {path}'
  fake.replies |= {cancel: result(order_row(status='canceled')), place: result(None)}
  fake.lost.add(place)
  found = await venue.market(market)
  fake.fail(502)
  inside: Any = type(found).replace_order
  with RETRIED.use(), pytest.raises(NetworkError, match='the order may exist'):
    await inside.__wrapped__(found, 'A1', LIMIT)
  assert [path for path, _ in fake.writes] == [cancel, cancel, place]


@pytest.mark.parametrize('market,path', KINDS)
async def test_several_orders_are_sent_once_each(
  venue: OndoPerpsMarket, fake: Fake, market: str, path: str
):
  """Whatever retries the caller has. Each error names its own order."""
  cancel, place = f'DELETE {path}/A1', f'POST {path}'
  fake.replies |= {cancel: result(order_row(status='canceled')), place: result(None)}
  fake.lost.add(place)
  found = await venue.market(market)
  bad: Order = {**LIMIT, 'price': 'NaN'}
  with RETRIED.use():
    placed = await found.place_orders([LIMIT, LIMIT, bad])
    replaced = await found.replace_orders([('A1', LIMIT), ('A1', bad)])
  sent = [body['clientOrderId'] for path, body in fake.writes if path == place]
  assert len(sent) == len(set(sent)) == 3
  assert len(fake.writes) == 4
  *lost, invalid = placed
  assert all(isinstance(error, NetworkError) for error in [*lost, replaced[0]])
  assert all(any(id in str(e) for e in [*lost, replaced[0]]) for id in sent)
  assert type(invalid) is type(replaced[1]) is BadRequest


@pytest.mark.parametrize('market,path', KINDS)
async def test_replacing_an_order_that_is_gone(
  venue: OndoPerpsMarket, fake: Fake, market: str, path: str
):
  """The new order is placed all the same."""
  fake.replies[f'POST {path}'] = result(order_row('A2'))
  found = await venue.market(market)
  fake.fail(409, 'order_already_fully_filled')
  assert (await found.replace_order('A1', LIMIT)).id == 'A2'


@pytest.mark.parametrize('market,path', KINDS)
@pytest.mark.parametrize(
  'status,code,in_doubt',
  [
    (502, None, True),
    (503, 'unknown_outcome', True),
    (400, 'service_unavailable', True),
    (400, 'post_only_has_match', False),
    (400, 'clientOrderID_collision', False),
    (401, 'auth_invalid', False),
    (403, 'forbidden', False),
    (429, 'too_many_requests', False),
  ],
)
async def test_the_error_says_whether_the_order_may_exist(
  venue: OndoPerpsMarket,
  fake: Fake,
  market: str,
  path: str,
  status: int,
  code: str | None,
  in_doubt: bool,
):
  """Only when the answer does not settle it."""
  found = await venue.market(market)
  fake.fail(status, code)
  with pytest.raises(ApiError) as caught:
    await found.place_order(LIMIT)
  assert ('the order may exist' in str(caught.value)) is in_doubt


@pytest.mark.parametrize('market,path', KINDS)
async def test_an_unreadable_reply_leaves_the_order_in_doubt(
  venue: OndoPerpsMarket, fake: Fake, market: str, path: str
):
  """Ondo Perps took the order."""
  fake.replies[f'POST {path}'] = result({'orderId': 'A1'})
  found = await venue.market(market)
  with pytest.raises(ValidationError, match='the order may exist'):
    await found.place_order(LIMIT)


@pytest.mark.parametrize('id', [PERP, SPOT])
async def test_an_order_that_never_left(venue: OndoPerpsMarket, id: str):
  """There is nothing to look for."""
  market = await venue.market(id)
  venue.shared.client.api.base_url = 'http://127.0.0.1:1'
  with pytest.raises(NetworkError) as caught:
    await market.place_order(LIMIT)
  assert 'may exist' not in str(caught.value)


@pytest.mark.parametrize('id', [PERP, SPOT])
@pytest.mark.parametrize(
  'wrong',
  [{'price': 'NaN'}, {'price': 0}, {'qty': 'NaN'}, {'qty': 'Infinity'}, {'qty': 0}],
)
async def test_an_invalid_order_is_not_sent(
  venue: OndoPerpsMarket, fake: Fake, id: str, wrong: Any
):
  """It raises `BadRequest`, not a refusal by the venue, and a replaced order keeps
  resting."""
  market = await venue.market(id)
  order: Any = {**LIMIT, **wrong}
  for call in (market.place_order(order), market.replace_order('A1', order)):
    with pytest.raises(BadRequest) as caught:
      await call
    assert type(caught.value) is BadRequest
  assert fake.writes == []


async def test_a_final_reply_is_not_confirmed(venue: OndoPerpsMarket, fake: Fake):
  """An order that closed on arrival is answered with its fill, without another read."""
  fake.replies[f'POST {PERP_ORDERS}'] = result(
    order_row(status='canceled', filledSize='0.001', timeInForce='IOC')
  )
  market = await venue.market(PERP)
  response = await market.place_order(
    {**LIMIT, 'type': 'MARKET'}, confirm=timedelta(seconds=5)
  )
  assert response.filled_qty == Decimal('0.001')
  assert fake.asked(f'{PERP_ORDERS}/A1') == []


async def test_confirm_waits_for_the_end(venue: OndoPerpsMarket, fake: Fake):
  """An order that rests is read until it closes."""
  fake.replies[f'POST {PERP_ORDERS}'] = result(order_row())
  fake.replies[f'{PERP_ORDERS}/A1'] = result(
    order_row(status='fullyfilled', filledSize='0.002')
  )
  market = await venue.market(PERP)
  response = await market.place_order(LIMIT, confirm=timedelta(seconds=5))
  assert response.filled_qty == Decimal('0.002')


@pytest.mark.parametrize('market,path', KINDS)
async def test_cancel(venue: OndoPerpsMarket, fake: Fake, market: str, path: str):
  """One order by id, or every order of the market in one request."""
  fake.replies[f'DELETE {path}/A1'] = result(order_row(status='canceled'))
  fake.replies[f'DELETE {path}'] = {'success': True}
  found = await venue.market(market)
  await found.cancel_order('A1')
  await found.cancel_open_orders()
  symbol = market.partition(':')[2]
  assert fake.writes == [
    (f'DELETE {path}/A1', {}),
    (f'DELETE {path}', {'market': symbol}),
  ]


@pytest.mark.parametrize('market', [PERP, SPOT])
@pytest.mark.parametrize(
  'status,code',
  [
    (404, 'order_not_found'),
    (409, 'order_already_canceled'),
    (409, 'order_already_fully_filled'),
  ],
)
async def test_cancel_an_order_that_is_not_open(
  venue: OndoPerpsMarket, fake: Fake, market: str, status: int, code: str
):
  """Closed or unknown, it is `OrderNotFound`."""
  found = await venue.market(market)
  fake.fail(status, code)
  with pytest.raises(OrderNotFound):
    await found.cancel_order('A1')


async def test_an_unclear_cancel_is_not_order_not_found(
  venue: OndoPerpsMarket, fake: Fake
):
  """The order may still rest."""
  market = await venue.market(PERP)
  fake.fail(409, 'order_not_in_cancelable_state')
  with pytest.raises(BadRequest):
    await market.cancel_order('A1')


@pytest.mark.parametrize('market,path', KINDS)
async def test_query_order(venue: OndoPerpsMarket, fake: Fake, market: str, path: str):
  """Open or closed, with amounts signed by the side."""
  symbol = market.partition(':')[2]
  fake.replies[f'{path}/A1'] = result(
    order_row(market=symbol, side='sell', filledSize='0.001')
  )
  found = await venue.market(market)
  order = await found.query_order('A1')
  assert order is not None and order.active
  assert (order.qty, order.filled_qty) == (Decimal('-0.002'), Decimal('-0.001'))
  fake.replies[f'{path}/A1'] = result(order_row(market=symbol, status='canceled'))
  order = await found.query_order('A1')
  assert order is not None and not order.active
  fake.replies[f'{path}/client%3Amine'] = result(order_row(market=symbol))
  assert await found.query_order('client:mine') is not None


async def test_query_order_finds_none(venue: OndoPerpsMarket, fake: Fake):
  """An unknown id, another market's order or a stop loss is `None`; another failure
  raises."""
  market = await venue.market(PERP)
  fake.fail(404, 'order_not_found')
  assert await market.query_order('A1') is None
  fake.replies[f'{PERP_ORDERS}/A1'] = result(order_row(market='ETH-USD.P'))
  assert await market.query_order('A1') is None
  fake.replies[f'{PERP_ORDERS}/A1'] = result(
    order_row(type='stopMarket', status='untriggered')
  )
  assert await market.query_order('A1') is None
  fake.fail(400, 'bad_request')
  with pytest.raises(BadRequest):
    await market.query_order('A1')


@pytest.mark.parametrize('market,path', KINDS)
async def test_open_orders(venue: OndoPerpsMarket, fake: Fake, market: str, path: str):
  """Every page of the market's open orders."""
  fake.rows[path] = [order_row(str(i)) for i in range(1001)]
  orders = await (await venue.market(market)).open_orders()
  assert [order.id for order in orders] == [str(i) for i in range(1001)]
  symbol = market.partition(':')[2]
  asked = [(q['market'], q['status']) for q in fake.asked(path)]
  assert asked == [(symbol, 'open')] * 2


async def test_open_orders_leave_stops_out(venue: OndoPerpsMarket, fake: Fake):
  """A take profit or stop loss of a whole position has no size."""
  stop = order_row('stop', type='stopMarket', price='0', closePosition=True)
  del stop['size']
  fake.rows[PERP_ORDERS] = [stop, order_row()]
  orders = await (await venue.market(PERP)).open_orders()
  assert [order.id for order in orders] == ['A1']


async def test_client_order_ids_differ(venue: OndoPerpsMarket):
  """At most the venue's 64 characters."""
  market = await venue.market(PERP)
  ids = {market.random_client_order_id() for _ in range(2)}
  assert len(ids) == 2 and all(id is not None and len(id) <= 64 for id in ids)
