"""What must hold for no order to be doubled."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_core import exceptions as typed
from typed_gate.core.envelope import error as gate_error
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  BadRequest,
  Context,
  Error,
  MissingData,
  NetworkError,
  OrderRejected,
  PositionLimitExceeded,
  RateLimited,
  ValidationError,
)
from tribulnation.sdk.market import Market, Order, PerpMarket, SpotMarket

from .fakes import Answers, Api

ORDER: Order = {
  'type': 'LIMIT',
  'qty': '0.05',
  'price': '50000',
  'client_order_id': 't-mine',
}
REFUSED = [
  'INVALID_PARAM_VALUE',
  'INVALID_PARAM',
  'INVALID_PROTOCOL',
  'INVALID_ARGUMENT',
  'INVALID_REQUEST_BODY',
  'MISSING_REQUIRED_PARAM',
  'BAD_REQUEST',
  'INVALID_PRECISION',
  'AMOUNT_TOO_LITTLE',
  'AMOUNT_TOO_MUCH',
  'SIZE_TOO_SMALL',
  'SIZE_TOO_LARGE',
  'PRICE_TOO_DEVIATED',
  'PRICE_OVER_LIQUIDATION',
  'PRICE_OVER_BANKRUPT',
  'INVALID_CURRENCY',
  'INVALID_CURRENCY_PAIR',
  'CONTRACT_NOT_FOUND',
  'CONTRACT_IN_DELISTING',
  'BALANCE_NOT_ENOUGH',
  'QUANTITY_NOT_ENOUGH',
  'MARGIN_BALANCE_NOT_ENOUGH',
  'INITIAL_MARGIN_TOO_LOW',
  'TRADE_RESTRICTED',
  'INSUFFICIENT_AVAILABLE',
  'LIQUIDATE_IMMEDIATELY',
  'USER_NOT_FOUND',
  'TOO_MANY_ORDERS',
  'POC_FILL_IMMEDIATELY',
  'ORDER_POC_IMMEDIATE',
  'INCREASE_POSITION',
  'FOK_NOT_FILL',
  'ORDER_FOK',
  'CONTRACT_NO_COUNTER',
  'ORDER_BOOK_NOT_FOUND',
  'POSITION_EMPTY',
  'POSITION_NOT_FOUND',
  'REDUCE_EXCEEDED',
  'EXPIRED_ORDER',
]
"""Written out again: a label added to the package must be added here on purpose."""
IN_DOUBT = [
  'INTERNAL',
  'SERVER_ERROR',
  'TOO_BUSY',
  'ORDER_EXISTS',
  'DUPLICATE_REQUEST',
  'REPEATED_CREATION',
  'REQUEST_CANCELLED',
  'CANCEL_FAIL',
  'ORDER_NOT_FOUND',
  'A_NEW_LABEL',
  '',
]


@pytest.fixture
def spot_orders(api: Api) -> Answers:
  """Orders on pairs."""
  return api('spot.create_order', Answers(None))


@pytest.fixture
def perp_orders(api: Api) -> Answers:
  """Orders on contracts."""
  return api('futures.create_order', Answers(None))


async def failure(market: Market, orders: Answers, raised: Any) -> Error:
  """The error that placing the order raises, after sending it once."""
  orders.calls.clear()
  orders.rows = raised
  with pytest.raises(Error) as caught:
    await market.place_order(ORDER)
  assert len(orders.calls) == 1
  return caught.value


def assert_in_doubt(error: Error, orders: Answers):
  """It is no refusal, and it says which order to look for, where, and from when."""
  assert not isinstance(error, OrderRejected)
  text = str(error)
  assert 'client order id t-mine: the order may exist' in text
  assert 'open_orders() and trades_history()' in text
  deadline: datetime = orders.calls[0]['x_gate_exptime']
  assert f'{deadline:%Y-%m-%d %H:%M:%S} UTC' in text


@pytest.mark.parametrize('label', REFUSED)
async def test_refusals(
  spot: SpotMarket,
  perp: PerpMarket,
  spot_orders: Answers,
  perp_orders: Answers,
  label: str,
):
  """Whatever class the client gives the label."""
  raised = gate_error(label, 'why', status=400)
  for market, orders in ((spot, spot_orders), (perp, perp_orders)):
    error = await failure(market, orders, raised)
    assert type(error) is OrderRejected and label in str(error)


async def test_the_risk_limit(perp: PerpMarket, perp_orders: Answers):
  """It has its own class."""
  raised = gate_error('RISK_LIMIT_EXCEEDED', 'why', status=400)
  assert type(await failure(perp, perp_orders, raised)) is PositionLimitExceeded


@pytest.mark.parametrize('status', [400, 500])
@pytest.mark.parametrize('label', IN_DOUBT)
async def test_labels_that_do_not_prove_a_refusal(
  perp: PerpMarket, perp_orders: Answers, label: str, status: int
):
  """The order may exist."""
  raised = gate_error(label, 'why', status=status)
  assert_in_doubt(await failure(perp, perp_orders, raised), perp_orders)


@pytest.mark.parametrize(
  ('raised', 'expected'),
  [
    (typed.NetworkError('lost', sent=True), NetworkError),
    (typed.NetworkError('lost'), NetworkError),
    (typed.ValidationError('not what was expected'), ValidationError),
    (typed.ApiError('HTTP 502'), ApiError),
    (typed.AuthError('HTTP 401'), AuthError),
    (typed.RateLimited('HTTP 429'), RateLimited),
    (typed.BadRequest('HTTP 400'), BadRequest),
    (typed.BadRequest(), BadRequest),
  ],
)
async def test_errors_without_a_label(
  spot: SpotMarket, spot_orders: Answers, raised: Exception, expected: type[Error]
):
  """They keep their class: something before Gate can have answered."""
  error = await failure(spot, spot_orders, raised)
  assert type(error) is expected
  assert_in_doubt(error, spot_orders)


@pytest.mark.parametrize(
  ('raised', 'expected'),
  [
    (gate_error('INVALID_KEY', 'why', status=401), AuthError),
    (gate_error('FORBIDDEN', 'why', status=403), AuthError),
    (gate_error('TOO_MANY_REQUESTS', 'why', status=429), RateLimited),
    (typed.NetworkError('no connection', sent=False), NetworkError),
    (typed.BadRequest('Invalid request, not sent: why'), BadRequest),
  ],
)
async def test_orders_that_gate_never_read(
  perp: PerpMarket, perp_orders: Answers, raised: Exception, expected: type[Error]
):
  """They keep their class, and do not send the caller to look for the order."""
  error = await failure(perp, perp_orders, raised)
  assert type(error) is expected and 'may exist' not in str(error)


async def test_an_answer_without_an_order_id(
  spot: SpotMarket, perp: PerpMarket, spot_orders: Answers, perp_orders: Answers
):
  """The order exists, and only its client order ID can find it."""
  for market, orders in ((spot, spot_orders), (perp, perp_orders)):
    error = await failure(market, orders, {'status': 'open', 'left': Decimal(1)})
    assert type(error) is MissingData
    assert_in_doubt(error, orders)


async def test_a_generated_id_is_named(perp: PerpMarket, perp_orders: Answers):
  """The caller never saw it."""
  perp_orders.rows = typed.NetworkError('lost', sent=True)
  with pytest.raises(NetworkError) as caught:
    await perp.place_order({'type': 'LIMIT', 'qty': '0.05', 'price': 50000})
  assert perp_orders.calls[0]['args'][0]['text'] in str(caught.value)


async def test_an_order_is_sent_once(
  spot: SpotMarket, perp: PerpMarket, spot_orders: Answers, perp_orders: Answers
):
  """A caller's retries, active inside `place_order`, repeat reads but never the order."""
  for market, orders in ((spot, spot_orders), (perp, perp_orders)):
    inside: Any = type(market).place_order
    orders.rows = typed.NetworkError('lost', sent=True)
    with Context().retried(NetworkError, max_retries=3, base_delay=0).use():
      with pytest.raises(NetworkError):
        await inside.__wrapped__(market, ORDER)
    assert len(orders.calls) == 1


async def test_a_replacement_is_sent_once(
  perp: PerpMarket, api: Api, perp_orders: Answers
):
  """Its cancel is repeated, the new order is not."""
  answers: list[Any] = [typed.NetworkError('lost', sent=True), {}]

  def answer(*_: Any, **__: Any) -> Any:
    """Fail, then cancel."""
    return answers.pop(0)

  cancels = api('futures.cancel_order', Answers(answer))
  perp_orders.rows = typed.NetworkError('lost', sent=True)
  inside: Any = type(perp).replace_order
  with Context().retried(NetworkError, max_retries=3, base_delay=0).use():
    with pytest.raises(NetworkError):
      await inside.__wrapped__(perp, '7', ORDER)
  assert len(cancels.calls) == 2 and len(perp_orders.calls) == 1


async def test_the_deadline_is_soon(perp: PerpMarket, perp_orders: Answers):
  """A caller that waits for it does not wait long."""
  now = datetime.now(timezone.utc)
  await failure(perp, perp_orders, typed.NetworkError('lost'))
  assert perp_orders.calls[0]['x_gate_exptime'] - now < timedelta(seconds=6)
