"""Order placement, cancellation and lookup. Order ids are Pacifica's integers, as
strings."""

from decimal import Decimal

from typing_extensions import Mapping, Sequence
from typed_pacifica import BadRequest as ClientBadRequest
from typed_pacifica.orders.cancel_all import CancelAllResult
from typed_pacifica.orders.history_by_id import OrderEvent
from typed_pacifica.orders.open import OpenOrder
from typed_pacifica.orders.schemas import CreatedOrder
from typed_pacifica.schemas import ChangeResult, ImmediateLimitOrder, RestingLimitOrder
from tribulnation.sdk.core import OpenInterestCapped, OrderNotFound, OrderRejected
from tribulnation.sdk.market import Order, OrderResponse, OrderState, Settings
from tribulnation.sdk.util import to_decimal

from ..core import Shared
from .common import signed

OPEN_INTEREST_CAP = 41
"""The code of an order refused because the market's open interest is at its cap."""
DUPLICATE_CLIENT_ID = 36
"""The documented code of an order whose client order id was already used. Pacifica also
sends it as `permanent_validation_failure`, told apart by its message."""
NOT_OPEN = (5, 6)
"""Codes of a cancel of an order that is not open: 6 as documented, 5 as observed on
testnet (2026-12-23)."""


def reduce_only(settings: Settings) -> bool:
  """Whether `settings['pacifica']` asks for a reduce-only order.

  Raises:
    ValueError: It has another key, or a value that is not a bool: left out, an order
      meant only to close a position could open one.
  """
  venue = settings.get('pacifica', {})
  if not isinstance(venue, Mapping):
    raise ValueError(f'Pacifica settings must be a mapping, got {venue!r}')
  value = venue.get('reduce_only', False)
  if set(venue) - {'reduce_only'} or not isinstance(value, bool):
    raise ValueError(f'Pacifica orders only take a bool `reduce_only`, got {venue}')
  return value


def order_request(
  symbol: str, order: Order, settings: Settings = {}
) -> RestingLimitOrder | ImmediateLimitOrder:
  """Pacifica's request for an SDK order: always a limit order, `GTC` for `LIMIT`, `ALO`
  for `POST_ONLY` and `IOC` for `MARKET`.

  Not Pacifica's own market order: it is bounded by a slippage percentage, not a price.

  Raises:
    ValueError: The settings are not Pacifica's (see `reduce_only`).
  """
  qty = to_decimal(order['qty'])
  side = 'bid' if qty > 0 else 'ask'
  amount, price = abs(qty), to_decimal(order['price'])
  request: RestingLimitOrder | ImmediateLimitOrder
  if order['type'] == 'MARKET':
    request = ImmediateLimitOrder(
      symbol=symbol,
      side=side,
      price=price,
      amount=amount,
      tif='IOC',
      reduce_only=reduce_only(settings),
    )
  else:
    request = RestingLimitOrder(
      symbol=symbol,
      side=side,
      price=price,
      amount=amount,
      tif='ALO' if order['type'] == 'POST_ONLY' else 'GTC',
      reduce_only=reduce_only(settings),
    )
  client_id = order.get('client_order_id')
  if client_id is not None:
    request['client_order_id'] = client_id
  return request


async def place_order(
  shared: Shared, symbol: str, order: Order, settings: Settings = {}
) -> OrderResponse:
  """Send one order. The reply is only its id, so `filled_qty` is `None`.

  Raises:
    AuthError: The client has no private key.
    OrderRejected: Pacifica refused the order: nothing rests.
    BadRequest: The client order id was already used, so the earlier order may rest; or
      the order is invalid and was not sent.
    ApiError: The outcome is unknown: this order may rest.
    ValueError: The settings are not Pacifica's.
  """
  request = order_request(symbol, order, settings)

  async def send() -> CreatedOrder:
    """Send it. A client `BadRequest` proves nothing was placed; every unknown outcome,
    a proxy's reply included, is another error. One without a code is the client's own,
    for an invalid order it did not send."""
    try:
      return await shared.client.orders.create_limit(request)
    except ClientBadRequest as exc:
      if exc.code in (None, DUPLICATE_CLIENT_ID) or 'Duplicate client' in str(exc):
        raise
      elif exc.code == OPEN_INTEREST_CAP:
        raise OpenInterestCapped(*exc.args) from exc
      else:
        raise OrderRejected(*exc.args) from exc

  placed = await shared.call(send)
  return OrderResponse(id=str(placed['order_id']), details=placed)


async def cancel_order(shared: Shared, symbol: str, id: str) -> ChangeResult:
  """Cancel one order.

  Raises:
    AuthError: The client has no private key.
    OrderNotFound: The order is not open (filled, cancelled or unknown).
  """

  async def send() -> ChangeResult:
    """Send it, telling an order that is not open apart."""
    try:
      return await shared.client.orders.cancel({'symbol': symbol, 'order_id': int(id)})
    except ClientBadRequest as exc:
      if exc.code in NOT_OPEN:
        raise OrderNotFound(*exc.args) from exc
      raise

  return await shared.call(send)


async def cancel_open_orders(shared: Shared, symbol: str) -> CancelAllResult:
  """Cancel every open order of the account in the market, in one request: stop,
  take-profit and TWAP orders included.

  Raises:
    AuthError: The client has no private key.
  """
  return await shared.call(
    lambda: shared.client.orders.cancel_all(
      {'all_symbols': False, 'symbol': symbol, 'exclude_reduce_only': False}
    )
  )


def order_state(
  o: OpenOrder | OrderEvent, *, price: Decimal, active: bool
) -> OrderState:
  """An order's amounts, signed by its side."""
  return OrderState(
    id=str(o['order_id']),
    price=price,
    qty=signed(o['initial_amount'], o['side']),
    filled_qty=signed(o['filled_amount'], o['side']),
    active=active,
    details=o,
  )


async def query_order(shared: Shared, symbol: str, id: str) -> OrderState | None:
  """Look an order up by id, open or closed; `None` when Pacifica does not know it or
  it belongs to another market. On mainnet Pacifica repeats an unknown answer for up to
  about 10 s, so `None` right after placing does not prove there is no order.

  Its events come newest first, each with the state it left the order in. A fill's
  `price` is the fill price, so the order's own is read from its newest other event.
  """

  async def fetch() -> Sequence[OrderEvent]:
    """The order's events, none for an unknown id."""
    try:
      return await shared.client.orders.history_by_id(int(id))
    except ClientBadRequest as exc:
      if exc.args[0] == 404:
        return []
      raise

  events = await shared.call(fetch)
  if events and (last := events[0])['symbol'] == symbol:
    prices = (e['price'] for e in events if not e['event_type'].startswith('fulfill_'))
    return order_state(
      last,
      price=next(prices, last['price']),
      active=last['order_status'] in ('open', 'partially_filled'),
    )


async def open_orders(shared: Shared, symbol: str) -> Sequence[OrderState]:
  """The account's resting limit orders in the market; stop, take-profit and TWAP orders
  are left out."""
  account = shared.require_account()
  found = await shared.call(lambda: shared.client.orders.open(account))
  return [
    order_state(o, price=o['price'], active=True)
    for o in found['data']
    if o['symbol'] == symbol and o['order_type'] == 'limit'
  ]
