"""Order placement, cancellation and lookup, of perpetual and spot markets."""

from uuid import uuid4

from typing_extensions import Mapping, Sequence
from typed_ondo_perps import AuthError as ClientAuthError
from typed_ondo_perps import BadRequest as ClientBadRequest
from typed_ondo_perps import Error as ClientError
from typed_ondo_perps import NetworkError as ClientNetworkError
from typed_ondo_perps import RateLimited as ClientRateLimited
from typed_ondo_perps.schemas import LimitOrder, Order as PerpRow, SpotLimitOrder
from typed_ondo_perps.schemas import SpotOrder as SpotRow
from tribulnation.sdk.core import (
  BadRequest,
  OrderNotFound,
  OrderRejected,
  PositionLimitExceeded,
)
from tribulnation.sdk.market import Order, OrderResponse, OrderState, Settings
from tribulnation.sdk.util import to_decimal

from ..core import Kind, Shared, wrap_exceptions
from .common import signed

Row = PerpRow | SpotRow
"""An order as Ondo Perps sends it."""

NOT_FOUND = 'order_not_found'
"""The code of an id that is no order of the account."""
NOT_OPEN = (NOT_FOUND, 'order_already_canceled', 'order_already_fully_filled')
"""Codes of a cancel of an order that is not open."""
DUPLICATE_CLIENT_ID = 'clientOrderID_collision'
"""The code of an order whose client order id was already used, even by a closed order."""
POSITION_LIMIT = 'net_position_too_large'
"""The code of an order that would take the position past the market's largest one."""
PAGE = 1000
"""Open orders per page."""


def reduce_only(settings: Settings) -> bool:
  """Whether `settings['ondo-perps']` asks for a reduce-only order.

  Raises:
    ValueError: It has another key, or a value that is not a bool: left out, an order
      meant only to close a position could open one.
  """
  venue = settings.get('ondo-perps', {})
  if not isinstance(venue, Mapping):
    raise ValueError(f'Ondo Perps settings must be a mapping, got {venue!r}')
  value = venue.get('reduce_only', False)
  if set(venue) - {'reduce_only'} or not isinstance(value, bool):
    raise ValueError(f'Ondo Perps orders only take a bool `reduce_only`, got {venue}')
  return value


def random_client_order_id() -> str:
  """32 random hexadecimal digits. Ondo Perps never takes an id twice."""
  return uuid4().hex


def order_request(market: str, order: Order) -> SpotLimitOrder:
  """Ondo Perps' request for an SDK order: always a limit order, `IOC` for `MARKET`.

  Not Ondo Perps' own market order, which has no price limit. It always has a client order
  id, the caller's or a random one, to find the order by if the reply is lost.

  Raises:
    BadRequest: The price or the size is not one an order can have.
  """
  qty, price = to_decimal(order['qty']), to_decimal(order['price'])
  if not (qty.is_finite() and price.is_finite() and qty != 0 and price > 0):
    raise BadRequest(f'Invalid order, not sent: size {qty}, price {price}')
  request = SpotLimitOrder(
    type='limit',
    market=market,
    side='buy' if qty > 0 else 'sell',
    price=price,
    size=abs(qty),
    timeInForce='IOC' if order['type'] == 'MARKET' else 'GTC',
    clientOrderId=order.get('client_order_id') or random_client_order_id(),
  )
  if order['type'] == 'POST_ONLY':
    request['postOnly'] = True
  return request


@wrap_exceptions
async def place_order(
  shared: Shared, kind: Kind, request: SpotLimitOrder, *, reduce_only: bool
) -> Row:
  """Send one order, once. The reply is the order after it met the book.

  Not an `SDK.method`, unlike `Shared.call`: a caller's retries would repeat it and place
  a second order.

  Raises:
    AuthError: The client has no API key, or it may not trade.
    RateLimited: Ondo Perps did not take the order.
    OrderRejected: Ondo Perps refused the order: nothing rests.
    BadRequest: The client order id was already used, so the earlier order may rest; or
      the order is invalid and was not sent.
    Error: Any other: the order may rest, and the text says how to find it.
  """
  try:
    if kind == 'perp':
      perp: LimitOrder = {**request, 'reduceOnly': reduce_only}
      return await shared.client.orders.create(perp)
    else:
      return await shared.client.spot.trading.place(request)
  except ClientBadRequest as exc:
    # It proves nothing was placed. The client's own, for an invalid order it did not
    # send, has no code.
    if exc.code in (None, DUPLICATE_CLIENT_ID):
      raise
    elif exc.code == POSITION_LIMIT:
      raise PositionLimitExceeded(*exc.args) from exc
    else:
      raise OrderRejected(*exc.args) from exc
  except (ClientAuthError, ClientRateLimited):
    raise
  except ClientError as exc:
    if not (isinstance(exc, ClientNetworkError) and exc.sent is False):
      exc.args = (*exc.args, in_doubt(request))
    raise


def in_doubt(request: SpotLimitOrder) -> str:
  """What to do about an order whose outcome is unknown."""
  id = request.get('clientOrderId')
  return (
    f"the order may exist: look for it with query_order('client:{id}') before sending "
    'it again. Not finding it at once proves nothing'
  )


def is_active(row: Row) -> bool:
  """Whether an order still rests."""
  return row['status'] not in ('fullyfilled', 'canceled')


def order_response(row: Row) -> OrderResponse:
  """What a placement answers: the id, and what filled on arrival."""
  return OrderResponse(id=row['orderId'], filled_qty=row['filledSize'], details=row)


async def cancel_order(shared: Shared, kind: Kind, id: str) -> Row:
  """Cancel one order.

  Raises:
    AuthError: The client has no API key, or it may not trade.
    OrderNotFound: The order is not open (filled, cancelled or unknown).
  """

  async def send() -> Row:
    """Send it, telling an order that is not open apart."""
    try:
      if kind == 'perp':
        return await shared.client.orders.cancel(id)
      else:
        return await shared.client.spot.trading.cancel(id)
    except ClientBadRequest as exc:
      if exc.code in NOT_OPEN:
        raise OrderNotFound(*exc.args) from exc
      raise

  return await shared.call(send)


async def cancel_open_orders(shared: Shared, market: str, kind: Kind):
  """Cancel every resting order of the account in the market, in one request. The take
  profit and stop loss of a position stay, and so does a running TWAP."""
  api = shared.client.orders if kind == 'perp' else shared.client.spot.trading
  await shared.call(lambda: api.cancel_all(market))


def order_state(row: Row) -> OrderState | None:
  """An order's amounts, signed by its side; `None` for a take profit or stop loss, which
  can have no size."""
  size = row.get('size')
  if row['type'] in ('limit', 'market') and size is not None:
    return OrderState(
      id=row['orderId'],
      price=row['price'],
      qty=signed(size, row['side']),
      filled_qty=signed(row['filledSize'], row['side']),
      active=is_active(row),
      details=row,
    )


async def query_order(
  shared: Shared, market: str, kind: Kind, id: str
) -> OrderState | None:
  """Look an order up by id, open or closed; `None` when the account has none in the
  market, or it is a take profit or stop loss."""

  async def fetch() -> Row | None:
    """The order, `None` for an unknown id."""
    try:
      if kind == 'perp':
        return await shared.client.orders.get(id)
      else:
        return await shared.client.spot.trading.order(id)
    except ClientBadRequest as exc:
      if exc.code != NOT_FOUND:
        raise

  row = await shared.call(fetch)
  if row is not None and row['market'] == market:
    return order_state(row)


async def open_orders(shared: Shared, market: str, kind: Kind) -> Sequence[OrderState]:
  """The account's resting orders in the market, take profits and stop losses left out."""
  if kind == 'perp':
    pages = shared.client.orders.list_paged(market=market, status='open', limit=PAGE)
  else:
    pages = shared.client.spot.trading.orders_paged(
      market=market, status='open', limit=PAGE
    )
  return [
    state
    async for page in pages.via(shared.call)
    for row in page
    if (state := order_state(row)) is not None
  ]
