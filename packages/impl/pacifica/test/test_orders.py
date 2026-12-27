"""Order requests, refusals, confirmation, cancellation and lookup."""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

from typing_extensions import Any, Literal, cast

import pytest
from typed_pacifica import BadRequest as ClientBadRequest
from typed_pacifica import Pacifica
from typed_pacifica.core.envelope import raise_rest_error

from tribulnation.pacifica.core import Shared
from tribulnation.pacifica.market.markets import PacificaPerpMarket, PacificaSpotMarket
from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  OpenInterestCapped,
  OrderNotFound,
  OrderRejected,
)
from tribulnation.sdk.market import Order, Settings

CLIENT_ID = '7d9e38e0-f61d-4431-a20a-a0d1f4b50cf8'


def refusal(
  *, status: int, code: int, error_id: str = 'unspecified', error: str = 'refused'
) -> Exception:
  """The exception the client raises for a refused REST call."""
  body: dict[str, Any] = {
    'success': False,
    'error': error,
    'code': code,
    'error_id': error_id,
  }
  try:
    raise_rest_error(status, body)
  except Exception as exc:
    return exc


def unclear(status: int, payload: Any) -> Exception:
  """The exception the client raises for a reply that is not Pacifica's own refusal."""
  try:
    raise_rest_error(status, payload)
  except Exception as exc:
    return exc


def event(kind: str, status: str, **overrides: Any) -> dict[str, Any]:
  """An `orders.history_by_id` event of a BTC sell."""
  row: dict[str, Any] = {
    'order_id': 5,
    'symbol': 'BTC',
    'side': 'ask',
    'price': Decimal(50000),
    'initial_amount': Decimal('0.2'),
    'filled_amount': Decimal(0),
    'event_type': kind,
    'order_status': status,
  }
  return row | overrides


def perp(**orders: Any) -> tuple[PacificaPerpMarket, Any]:
  """BTC over a fake client whose `orders` answer as given, and those orders."""
  fake = SimpleNamespace(
    create_limit=AsyncMock(return_value={'order_id': 5}),
    cancel=AsyncMock(return_value={'success': True}),
    cancel_all=AsyncMock(return_value={'cancelled_count': 2}),
    history_by_id=AsyncMock(return_value=[]),
  )
  vars(fake).update(orders)
  client = cast(Pacifica, SimpleNamespace(orders=fake))
  return PacificaPerpMarket(
    shared=Shared(client=client, address='addr'), symbol='BTC'
  ), fake


@pytest.mark.parametrize(
  'type,tif', [('LIMIT', 'GTC'), ('POST_ONLY', 'ALO'), ('MARKET', 'IOC')]
)
async def test_every_type_is_a_limit_order(
  type: Literal['LIMIT', 'POST_ONLY', 'MARKET'], tif: str
):
  """The type picks the time in force, the sign the side; the reply has no fill."""
  market, orders = perp()
  response = await market.place_order({'type': type, 'qty': -0.1, 'price': '50000'})
  assert response.id == '5' and response.filled_qty is None
  orders.create_limit.assert_awaited_once_with(
    {
      'symbol': 'BTC',
      'side': 'ask',
      'price': Decimal(50000),
      'amount': Decimal('0.1'),
      'tif': tif,
      'reduce_only': False,
    }
  )


async def test_client_order_ids_are_sent_unchanged():
  """A given id is sent, `None` is left out, and generated ones are UUIDs."""
  market, orders = perp()
  order: Order = {'type': 'LIMIT', 'qty': 1, 'price': 1, 'client_order_id': CLIENT_ID}
  await market.place_order(order)
  sent = orders.create_limit.await_args.args[0]
  assert sent['side'] == 'bid' and sent['client_order_id'] == CLIENT_ID
  await market.place_order({**order, 'client_order_id': None})
  assert 'client_order_id' not in orders.create_limit.await_args.args[0]
  UUID(market.random_client_order_id())


@pytest.mark.parametrize('type', ['LIMIT', 'POST_ONLY', 'MARKET'])
async def test_reduce_only(type: Literal['LIMIT', 'POST_ONLY', 'MARKET']):
  """The setting reaches the order, whatever its type."""
  market, orders = perp()
  order: Order = {'type': type, 'qty': 1, 'price': 1}
  await market.place_order(order, settings={'pacifica': {'reduce_only': True}})
  assert orders.create_limit.await_args.args[0]['reduce_only'] is True


@pytest.mark.parametrize('venue', [{'reduceOnly': True}, {'reduce_only': 'true'}, None])
async def test_unknown_settings_send_nothing(venue: Any):
  """A misspelled setting is refused before the order, or the cancel of a replace."""
  market, orders = perp()
  order: Order = {'type': 'LIMIT', 'qty': 1, 'price': 1}
  settings: Settings = {'pacifica': venue}
  with pytest.raises(ValueError, match='Pacifica'):
    await market.place_order(order, settings=settings)
  with pytest.raises(ValueError, match='Pacifica'):
    await market.replace_order('5', order, settings=settings)
  orders.create_limit.assert_not_awaited()
  orders.cancel.assert_not_awaited()


async def test_spot_orders():
  """The same order on a spot market; asking for reduce-only sends nothing, not even the
  cancel of a replace."""
  btc, orders = perp()
  market = PacificaSpotMarket(shared=btc.shared, symbol='SOL-USDC')
  order: Order = {'type': 'LIMIT', 'qty': 1, 'price': 1}
  await market.place_order(order, settings={'pacifica': {'reduce_only': False}})
  sent = orders.create_limit.await_args.args[0]
  assert (sent['symbol'], sent['reduce_only']) == ('SOL-USDC', False)
  settings: Settings = {'pacifica': {'reduce_only': True}}
  with pytest.raises(ValueError, match='reduce-only'):
    await market.place_order(order, settings=settings)
  with pytest.raises(ValueError, match='reduce-only'):
    await market.replace_order('5', order, settings=settings)
  assert orders.create_limit.await_count == 1
  orders.cancel.assert_not_awaited()


async def test_replace_order_cancels_then_places():
  """The new order takes the settings too."""
  market, orders = perp()
  await market.replace_order(
    '4',
    {'type': 'LIMIT', 'qty': 1, 'price': 1},
    settings={'pacifica': {'reduce_only': True}},
  )
  orders.cancel.assert_awaited_once_with({'symbol': 'BTC', 'order_id': 4})
  assert orders.create_limit.await_args.args[0]['reduce_only'] is True


async def test_confirm_reads_the_final_fill():
  """`confirm` polls the order until it is inactive: an IOC that found no match ends
  `expired`, with nothing filled."""
  market, orders = perp(
    history_by_id=AsyncMock(
      side_effect=[
        [event('make', 'open')],
        [event('expired', 'cancelled'), event('make', 'open')],
      ]
    )
  )
  response = await market.place_order(
    {'type': 'MARKET', 'qty': '-0.2', 'price': '50000'}, confirm=timedelta(seconds=2)
  )
  assert response.filled_qty == 0 and orders.history_by_id.await_count == 2


@pytest.mark.parametrize(
  'error,expected',
  [
    (
      refusal(status=422, code=0, error_id='insufficient_balance'),
      OrderRejected,
    ),
    (refusal(status=422, code=0, error_id='invalid_amount'), OrderRejected),
    (refusal(status=400, code=400, error='Invalid tick'), OrderRejected),
    (
      refusal(status=422, code=41, error_id='permanent_validation_failure'),
      OpenInterestCapped,
    ),
    (
      refusal(status=422, code=36, error_id='permanent_validation_failure'),
      BadRequest,
    ),
    (
      refusal(
        status=422,
        code=0,
        error_id='permanent_validation_failure',
        error=f'Duplicate client order id: {CLIENT_ID}',
      ),
      BadRequest,
    ),
    (refusal(status=422, code=0), ApiError),
    (refusal(status=408, code=408), ApiError),
    (unclear(408, '<html>Request Timeout</html>'), ApiError),
    (unclear(302, ''), ApiError),
    (unclear(404, {'code': 5, 'message': 'Not Found'}), ApiError),
    (ClientBadRequest('Invalid request, not sent'), BadRequest),
    (unclear(409, {'message': 'conflict'}), ApiError),
    (unclear(499, '<html>'), ApiError),
    (refusal(status=503, code=503), ApiError),
  ],
)
async def test_placement_errors(error: Exception, expected: type[Exception]):
  """Only a definite refusal is `OrderRejected`: a duplicate client id may name a
  resting order, and an internal error, a timeout or a proxy's reply may have placed
  this one."""
  market, _ = perp(create_limit=AsyncMock(side_effect=error))
  with pytest.raises(ApiError) as caught:
    await market.place_order({'type': 'LIMIT', 'qty': 1, 'price': 1})
  assert type(caught.value) is expected


async def test_cancel_order():
  """The id goes out as an integer; an order that is not open is `OrderNotFound`."""
  market, orders = perp()
  await market.cancel_order('5')
  orders.cancel.assert_awaited_once_with({'symbol': 'BTC', 'order_id': 5})
  for code in (5, 6):
    market, _ = perp(
      cancel=AsyncMock(
        side_effect=refusal(status=422, code=code, error='Failed to cancel order')
      )
    )
    with pytest.raises(OrderNotFound):
      await market.cancel_order('5')


async def test_replace_order_stops_at_an_unclear_cancel():
  """A gateway's `5` is not Pacifica's: the old order may rest, so none is placed."""
  gone = unclear(404, {'code': 5, 'message': 'Not Found', 'details': []})
  market, orders = perp(cancel=AsyncMock(side_effect=gone))
  with pytest.raises(ApiError):
    await market.replace_order('4', {'type': 'LIMIT', 'qty': 1, 'price': 1})
  orders.create_limit.assert_not_awaited()


async def test_other_cancel_refusals_propagate():
  """Another refusal is not read as a missing order."""
  market, _ = perp(cancel=AsyncMock(side_effect=refusal(status=400, code=400)))
  with pytest.raises(BadRequest):
    await market.cancel_order('5')


async def test_cancel_open_orders_is_one_request():
  """Only this market's orders, reduce-only ones included."""
  market, orders = perp()
  await market.cancel_open_orders()
  orders.cancel_all.assert_awaited_once_with(
    {'all_symbols': False, 'symbol': 'BTC', 'exclude_reduce_only': False}
  )


async def test_query_order_reads_the_newest_event():
  """The newest event is the state; the price is the order's, not a fill's."""
  fill = event(
    'fulfill_market',
    'partially_filled',
    price=Decimal(50100),
    filled_amount=Decimal('0.1'),
  )
  market, _ = perp(history_by_id=AsyncMock(return_value=[fill, event('make', 'open')]))
  state = await market.query_order('5')
  assert state is not None and state.active and state.price == 50000
  assert (state.qty, state.filled_qty) == (Decimal('-0.2'), Decimal('-0.1'))


async def test_a_crossing_post_only_order_is_inactive():
  """Pacifica accepts it, then rejects it: nothing filled."""
  market, _ = perp(
    history_by_id=AsyncMock(return_value=[event('post_only_rejected', 'rejected')])
  )
  state = await market.query_order('5')
  assert state is not None and not state.active and state.filled_qty == 0


async def test_unknown_orders_are_none():
  """An unknown id and another market's order are `None`; other errors propagate."""
  missing = refusal(status=404, code=404, error='Order history not found')
  market, _ = perp(history_by_id=AsyncMock(side_effect=missing))
  assert await market.query_order('5') is None
  market, _ = perp(
    history_by_id=AsyncMock(return_value=[event('make', 'open', symbol='ETH')])
  )
  assert await market.query_order('5') is None
  for error in (refusal(status=400, code=400), unclear(404, '<html>Not Found</html>')):
    market, _ = perp(history_by_id=AsyncMock(side_effect=error))
    with pytest.raises(ApiError):
      await market.query_order('5')


async def test_open_orders_are_this_markets_limit_orders():
  """The account-wide list is filtered to the market; stop orders are left out."""

  def resting(order_id: int, symbol: str, kind: str) -> dict[str, Any]:
    """An `orders.open` row."""
    return {
      'order_id': order_id,
      'symbol': symbol,
      'side': 'bid',
      'price': Decimal(40000),
      'initial_amount': Decimal(2),
      'filled_amount': Decimal(1),
      'order_type': kind,
    }

  rows = [
    resting(1, 'BTC', 'limit'),
    resting(2, 'ETH', 'limit'),
    resting(3, 'BTC', 'stop_loss_limit'),
  ]
  market, _ = perp(open=AsyncMock(return_value={'data': rows}))
  [order] = await market.open_orders()
  assert (order.id, order.qty, order.filled_qty) == ('1', 2, 1) and order.active
