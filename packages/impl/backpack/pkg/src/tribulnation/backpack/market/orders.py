"""Order placement, cancellation and lookup."""

from decimal import Decimal

from typing_extensions import Mapping, Sequence
from typed_backpack import ApiError as ClientApiError
from typed_backpack.order.history import HistoricalOrder
from typed_backpack.schemas import LimitOrderRequest
from typed_backpack.schemas import Order as OrderRow
from tribulnation.sdk.core import (
  BadRequest,
  MissingData,
  OrderNotFound,
  OrderRejected,
  PositionLimitExceeded,
)
from tribulnation.sdk.market import Order, OrderResponse, OrderState, Settings
from tribulnation.sdk.util import to_decimal

from ..core import Shared
from .common import signed

NOT_FOUND = 'RESOURCE_NOT_FOUND'
"""The code of an order that is not open."""
ENDED = ('INVALID_CLIENT_REQUEST', 'Order not found')
"""The code and message of a cancel of an order that already ended."""
REFUSED = frozenset(
  (
    'ACCOUNT_DEACTIVATED',
    'ACCOUNT_LIQUIDATING',
    'BORROW_LIMIT',
    'BORROW_REQUIRES_LEND_REDEEM',
    'INSUFFICIENT_FUNDS',
    'INSUFFICIENT_MARGIN',
    'INSUFFICIENT_SUPPLY',
    'INVALID_ASSET',
    'INVALID_CLIENT_REQUEST',
    'INVALID_MARKET',
    'INVALID_ORDER',
    'INVALID_PRICE',
    'INVALID_QUANTITY',
    'INVALID_RANGE',
    'INVALID_SYMBOL',
    'ORDER_LIMIT',
  )
)
"""The documented codes that say an order was refused. After any other, it may exist."""
ACTIVE = ('New', 'PartiallyFilled')
"""The statuses of an order in the book."""


def reduce_only(settings: Settings) -> bool:
  """Whether `settings['backpack']` asks for a reduce-only order.

  Raises:
    ValueError: It has another key, or a value that is not a bool: left out, an order
      meant only to close a position could open one.
  """
  venue = settings.get('backpack', {})
  if not isinstance(venue, Mapping):
    raise ValueError(f'Backpack settings must be a mapping, got {venue!r}')
  value = venue.get('reduce_only', False)
  if set(venue) - {'reduce_only'} or not isinstance(value, bool):
    raise ValueError(f'Backpack orders only take a bool `reduce_only`, got {venue}')
  return value


def client_id(value: str) -> int:
  """Backpack's client order id.

  Raises:
    BadRequest: It is not a 32-bit number written plainly, so it would not be reported
      back as given.
  """
  if not value.isdecimal() or str(int(value)) != value or int(value) >= 2**32:
    raise BadRequest(f'Backpack client order ids are 32-bit numbers, got {value!r}')
  return int(value)


def order_request(
  symbol: str, order: Order, *, reduce_only: bool = False
) -> LimitOrderRequest:
  """Backpack's request for an SDK order: always a limit order, `GTC` for `LIMIT`,
  post-only for `POST_ONLY` and `IOC` for `MARKET`.

  Not Backpack's own market order: it is bounded by a slippage, not a price.
  """
  qty = to_decimal(order['qty'])
  request = LimitOrderRequest(
    orderType='Limit',
    symbol=symbol,
    side='Bid' if qty > 0 else 'Ask',
    quantity=abs(qty),
    price=to_decimal(order['price']),
    timeInForce='IOC' if order['type'] == 'MARKET' else 'GTC',
  )
  if order['type'] == 'POST_ONLY':
    request['postOnly'] = True
  if reduce_only:
    request['reduceOnly'] = True
  own_id = order.get('client_order_id')
  if own_id is not None:
    request['clientId'] = client_id(own_id)
  return request


async def place_order(
  shared: Shared, symbol: str, order: Order, *, reduce_only: bool
) -> OrderResponse:
  """Send one order.

  Raises:
    AuthError: The client has no credentials, or Backpack refused them.
    OrderRejected: Backpack refused the order: nothing rests.
    BadRequest: The order is invalid and was not sent.
    ApiError: The outcome is unknown: this order may rest.
  """
  request = order_request(symbol, order, reduce_only=reduce_only)

  async def send() -> OrderRow:
    """Send it, telling the documented refusals apart from every unknown outcome."""
    try:
      return await shared.client.order.execute(request)
    except ClientApiError as exc:
      if exc.code == 'POSITION_LIMIT':
        raise PositionLimitExceeded(*exc.args) from exc
      elif exc.code in REFUSED:
        raise OrderRejected(*exc.args) from exc
      else:
        raise

  placed = await shared.call(send)
  expired = placed['status'] == 'Expired' and not placed['executedQuantity']
  if expired and request.get('timeInForce') == 'GTC':
    raise OrderRejected('Backpack expired the order on arrival', placed)
  return OrderResponse(
    id=placed['id'], filled_qty=placed['executedQuantity'], details=placed
  )


async def cancel_order(shared: Shared, symbol: str, id: str) -> OrderRow | None:
  """Cancel one order; `None` when Backpack accepted the cancel but has not run it yet.

  Raises:
    AuthError: The client has no credentials, or Backpack refused them.
    OrderNotFound: The order is not open (filled, cancelled or unknown).
  """

  async def send() -> OrderRow | None:
    """Send it, telling an order that is not open apart."""
    try:
      return await shared.client.order.cancel({'symbol': symbol, 'orderId': id})
    except ClientApiError as exc:
      if exc.code == NOT_FOUND or exc.args[:2] == ENDED:
        raise OrderNotFound(*exc.args) from exc
      raise

  return await shared.call(send)


async def cancel_open_orders(shared: Shared, symbol: str) -> list[OrderRow] | None:
  """Cancel every open order of the account in the market, in one request, trigger orders
  included."""
  return await shared.call(lambda: shared.client.order.cancel_open_orders(symbol))


def order_state(row: OrderRow | HistoricalOrder) -> OrderState:
  """An order's amounts, signed by its side.

  Raises:
    MissingData: It has no price or base quantity, like a market order, which the SDK
      never places, or Backpack sent no fill for it.
  """
  price, quantity = row.get('price'), row.get('quantity')
  filled = row.get('executedQuantity')
  if price is None or quantity is None or filled is None:
    raise MissingData(
      'Backpack sent an order without its price, base quantity or fill',
      market_id=row['symbol'],
      field='price/quantity/executedQuantity',
    )
  return OrderState(
    id=row['id'],
    price=price,
    qty=signed(quantity, row['side']),
    filled_qty=signed(filled, row['side']),
    active=row['status'] in ACTIVE,
    details=row,
  )


async def query_order(shared: Shared, symbol: str, id: str) -> OrderState | None:
  """Look an order up by id: in the book, else in the history. `None` when neither has it,
  which right after placing does not prove that there is no order."""

  async def fetch() -> OrderRow | HistoricalOrder | None:
    """The order, if Backpack knows it."""
    try:
      return await shared.client.order.get({'symbol': symbol, 'orderId': id})
    except ClientApiError as exc:
      if exc.code != NOT_FOUND:
        raise
    ended = await shared.client.order.history(order_id=id, symbol=symbol)
    return next((o for o in ended if o['id'] == id), None)

  row = await shared.call(fetch)
  return None if row is None else order_state(row)


async def open_orders(shared: Shared, symbol: str) -> Sequence[OrderState]:
  """The account's orders in the market's book; trigger orders that still wait are left
  out."""
  rows = await shared.call(lambda: shared.client.order.open_orders(symbol=symbol))
  return [order_state(o) for o in rows if o['status'] in ACTIVE]
