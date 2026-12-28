"""Order requests, refusals, confirmation, cancellation and lookup."""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
import json

from typing_extensions import Any, Literal, cast

import httpx
import pytest
from typed_backpack import AuthError as ClientAuthError
from typed_backpack import Backpack
from typed_backpack import BadRequest as ClientBadRequest
from typed_backpack import NetworkError as ClientNetworkError
from typed_backpack.core.errors import unwrap_http

from tribulnation.backpack.core import Shared
from tribulnation.backpack.market.markets import BackpackPerpMarket, BackpackSpotMarket
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  BadRequest,
  MissingData,
  NetworkError,
  OrderNotFound,
  OrderRejected,
  PositionLimitExceeded,
)
from tribulnation.sdk.market import Order, Settings

ORDER: Order = {'type': 'LIMIT', 'qty': 1, 'price': 1}
SYMBOL = 'SOL_USDC_PERP'


def refusal(status: int, code: str, message: str = 'refused') -> Exception:
  """The exception the client raises for an error of Backpack's."""
  return unclear(status, json.dumps({'code': code, 'message': message}))


def unclear(status: int, body: str) -> Exception:
  """The exception the client raises for an error reply."""
  try:
    unwrap_http(httpx.Response(status, text=body))
  except Exception as exc:
    return exc
  raise AssertionError('The client accepts this reply')


def row(status: str = 'New', **overrides: Any) -> dict[str, Any]:
  """An order as Backpack answers it: a sell of 2, half filled."""
  order: dict[str, Any] = {
    'id': '5',
    'symbol': SYMBOL,
    'side': 'Ask',
    'price': Decimal(100),
    'quantity': Decimal(2),
    'executedQuantity': Decimal(1),
    'status': status,
  }
  return order | overrides


def perp(**orders: Any) -> tuple[BackpackPerpMarket, Any]:
  """SOL over a fake client whose `order` calls answer as given, and those calls."""
  fake = SimpleNamespace(
    execute=AsyncMock(return_value=row()),
    cancel=AsyncMock(return_value=row('Cancelled')),
    cancel_open_orders=AsyncMock(return_value=[]),
    get=AsyncMock(side_effect=refusal(404, 'RESOURCE_NOT_FOUND')),
    history=AsyncMock(return_value=[]),
    open_orders=AsyncMock(return_value=[]),
  )
  vars(fake).update(orders)
  client = cast(Backpack, SimpleNamespace(order=fake))
  return BackpackPerpMarket(shared=Shared(client=client), symbol=SYMBOL), fake


@pytest.mark.parametrize(
  'type,sent',
  [
    ('LIMIT', {'timeInForce': 'GTC'}),
    ('POST_ONLY', {'timeInForce': 'GTC', 'postOnly': True}),
    ('MARKET', {'timeInForce': 'IOC'}),
  ],
)
async def test_every_type_is_a_limit_order(
  type: Literal['LIMIT', 'POST_ONLY', 'MARKET'], sent: dict[str, Any]
):
  """The price always goes out, and the sign of the quantity is the side."""
  market, orders = perp()
  response = await market.place_order({'type': type, 'qty': -0.1, 'price': '50000'})
  assert (response.id, response.filled_qty) == ('5', 1)
  orders.execute.assert_awaited_once_with(
    {
      'orderType': 'Limit',
      'symbol': SYMBOL,
      'side': 'Ask',
      'quantity': Decimal('0.1'),
      'price': Decimal(50000),
      **sent,
    }
  )


async def test_client_order_ids():
  """A given id goes out as a number, and `None` is left out."""
  market, orders = perp()
  await market.place_order({**ORDER, 'client_order_id': '4294967295'})
  assert orders.execute.await_args.args[0]['clientId'] == 4294967295
  await market.place_order({**ORDER, 'client_order_id': None})
  assert 'clientId' not in orders.execute.await_args.args[0]
  await market.place_order(
    {**ORDER, 'client_order_id': market.random_client_order_id()}
  )


@pytest.mark.parametrize('id', ['4294967296', '-1', '007', 'mine', '', '٣'])
async def test_client_order_ids_backpack_cannot_take(id: str):
  """Nothing is sent, not even the cancel of a replace."""
  market, orders = perp()
  order: Order = {**ORDER, 'client_order_id': id}
  with pytest.raises(BadRequest):
    await market.place_order(order)
  with pytest.raises(BadRequest):
    await market.replace_order('5', order)
  orders.execute.assert_not_awaited()
  orders.cancel.assert_not_awaited()


async def test_reduce_only():
  """The setting reaches the order, and only then."""
  market, orders = perp()
  await market.place_order(ORDER, settings={'backpack': {'reduce_only': True}})
  assert orders.execute.await_args.args[0]['reduceOnly'] is True
  await market.place_order(ORDER, settings={'backpack': {'reduce_only': False}})
  assert 'reduceOnly' not in orders.execute.await_args.args[0]


@pytest.mark.parametrize('venue', [{'reduceOnly': True}, {'reduce_only': 'true'}, None])
async def test_unknown_settings_send_nothing(venue: Any):
  """A misspelled setting is refused before the order, or the cancel of a replace."""
  market, orders = perp()
  settings: Settings = {'backpack': venue}
  with pytest.raises(ValueError, match='Backpack'):
    await market.place_order(ORDER, settings=settings)
  with pytest.raises(ValueError, match='Backpack'):
    await market.replace_order('5', ORDER, settings=settings)
  orders.execute.assert_not_awaited()
  orders.cancel.assert_not_awaited()


async def test_spot_orders_cannot_be_reduce_only():
  """Asking for it sends nothing."""
  sol, orders = perp()
  market = BackpackSpotMarket(shared=sol.shared, symbol='SOL_USDC')
  await market.place_order(ORDER, settings={'backpack': {'reduce_only': False}})
  assert orders.execute.await_args.args[0]['symbol'] == 'SOL_USDC'
  with pytest.raises(ValueError, match='reduce-only'):
    await market.place_order(ORDER, settings={'backpack': {'reduce_only': True}})
  assert orders.execute.await_count == 1


@pytest.mark.parametrize(
  'error,expected',
  [
    (refusal(400, 'INSUFFICIENT_FUNDS'), OrderRejected),
    (refusal(400, 'INSUFFICIENT_MARGIN'), OrderRejected),
    (refusal(400, 'INVALID_ORDER'), OrderRejected),
    (refusal(400, 'INVALID_PRICE'), OrderRejected),
    (refusal(400, 'POSITION_LIMIT'), PositionLimitExceeded),
    (refusal(401, 'UNAUTHORIZED'), AuthError),
    (refusal(503, 'TIMEOUT'), ApiError),
    (refusal(500, 'SERVER_ERROR'), ApiError),
    (refusal(503, 'MAINTENANCE'), ApiError),
    (refusal(400, 'SOMETHING_NEW'), ApiError),
    (unclear(400, 'Bad Request'), ApiError),
    (unclear(502, '<html>'), ApiError),
    (ClientBadRequest('Invalid request, not sent'), BadRequest),
    (ClientAuthError('No credentials'), AuthError),
    (ClientNetworkError('dropped'), NetworkError),
  ],
)
async def test_placement_errors(error: Exception, expected: type[Exception]):
  """Only a documented refusal is `OrderRejected`: after a timeout, a server error or an
  unknown answer the order may exist."""
  market, _ = perp(execute=AsyncMock(side_effect=error))
  with pytest.raises(Exception) as caught:
    await market.place_order(ORDER)
  assert type(caught.value) is expected


async def test_confirm_reads_the_final_fill():
  """`confirm` polls until the order is final: here it leaves the book for the history."""
  market, orders = perp(
    get=AsyncMock(side_effect=[row(), refusal(404, 'RESOURCE_NOT_FOUND')]),
    history=AsyncMock(return_value=[row('Filled', executedQuantity=Decimal(2))]),
  )
  response = await market.place_order(
    {'type': 'MARKET', 'qty': -2, 'price': 100}, confirm=timedelta(seconds=2)
  )
  assert response.filled_qty == 2
  orders.history.assert_awaited_once_with(order_id='5', symbol=SYMBOL)


async def test_an_unknown_fill_is_not_zero():
  """An ended order without its fill leaves `confirm` without an answer."""
  market, _ = perp(
    history=AsyncMock(return_value=[row('Filled', executedQuantity=None)])
  )
  with pytest.raises(MissingData):
    await market.query_order('5')
  response = await market.place_order(ORDER, confirm=timedelta(milliseconds=1))
  assert response.filled_qty is None


async def test_an_order_expired_on_arrival():
  """Refused when it should rest; an immediate order may simply not fill."""
  expired = row('Expired', executedQuantity=Decimal(0))
  market, _ = perp(execute=AsyncMock(return_value=expired))
  with pytest.raises(OrderRejected):
    await market.place_order({**ORDER, 'type': 'POST_ONLY'})
  response = await market.place_order({**ORDER, 'type': 'MARKET'})
  assert response.filled_qty == 0


async def test_cancel_order():
  """Backpack may answer before the cancel runs; an order not open is `OrderNotFound`."""
  market, orders = perp()
  await market.cancel_order('5')
  orders.cancel.assert_awaited_once_with({'symbol': SYMBOL, 'orderId': '5'})
  orders.cancel.return_value = None
  assert await market.cancel_order('5') is None
  orders.cancel.side_effect = refusal(404, 'RESOURCE_NOT_FOUND')
  with pytest.raises(OrderNotFound):
    await market.cancel_order('5')
  orders.cancel.side_effect = refusal(400, 'INVALID_CLIENT_REQUEST', 'Order not found')
  with pytest.raises(OrderNotFound):
    await market.cancel_order('5')
  orders.cancel.side_effect = refusal(400, 'INVALID_CLIENT_REQUEST')
  with pytest.raises(BadRequest):
    await market.cancel_order('5')
  orders.cancel.side_effect = unclear(404, 'Not Found')
  with pytest.raises(ApiError) as caught:
    await market.cancel_order('5')
  assert type(caught.value) is ApiError


async def test_cancel_open_orders_names_its_market():
  """Without a symbol Backpack would cancel the orders of every market."""
  market, orders = perp()
  await market.cancel_open_orders()
  orders.cancel_open_orders.assert_awaited_once_with(SYMBOL)


async def test_replace_order():
  """Cancel, then place; an unclear cancel places nothing."""
  market, orders = perp()
  settings: Settings = {'backpack': {'reduce_only': True}}
  await market.replace_order('4', ORDER, settings=settings)
  orders.cancel.assert_awaited_once_with({'symbol': SYMBOL, 'orderId': '4'})
  assert orders.execute.await_args.args[0]['reduceOnly'] is True
  orders.cancel.side_effect = refusal(404, 'RESOURCE_NOT_FOUND')
  await market.replace_order('4', ORDER)
  assert orders.execute.await_count == 2
  orders.execute.reset_mock()
  orders.cancel.side_effect = None
  orders.cancel.return_value = None
  with pytest.raises(ApiError, match='not cancelled'):
    await market.replace_order('4', ORDER)
  orders.cancel.side_effect = refusal(503, 'TIMEOUT')
  with pytest.raises(ApiError):
    await market.replace_order('4', ORDER)
  orders.execute.assert_not_awaited()


@pytest.mark.parametrize(
  'status,active',
  [('New', True), ('PartiallyFilled', True), ('Filled', False), ('Expired', False)],
)
async def test_query_order(status: str, active: bool):
  """Signed amounts, and whether the order is still in the book."""
  market, _ = perp(get=AsyncMock(return_value=row(status)))
  order = await market.query_order('5')
  assert order is not None
  assert (order.id, order.price, order.qty, order.filled_qty) == ('5', 100, -2, -1)
  assert order.active is active


async def test_query_order_that_is_not_there():
  """Neither open nor in the history; any other error of the lookup is raised."""
  market, orders = perp(history=AsyncMock(return_value=[row(id='6')]))
  assert await market.query_order('5') is None
  orders.get.side_effect = refusal(500, 'SERVER_ERROR')
  with pytest.raises(ApiError):
    await market.query_order('5')


async def test_a_market_order_cannot_be_read():
  """One placed elsewhere has no price: it raises instead of inventing one."""
  market, _ = perp(get=AsyncMock(return_value=row(price=None)))
  with pytest.raises(MissingData):
    await market.query_order('5')


async def test_open_orders_are_those_in_the_book():
  """A trigger order that still waits is left out."""
  market, orders = perp(
    open_orders=AsyncMock(return_value=[row(), row('TriggerPending', price=None)])
  )
  [order] = await market.open_orders()
  assert order.id == '5'
  orders.open_orders.assert_awaited_once_with(symbol=SYMBOL)
