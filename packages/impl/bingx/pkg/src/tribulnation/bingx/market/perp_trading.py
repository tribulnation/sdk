"""The requests of USDT-M perpetual orders, over what `trading` shares."""

from uuid import uuid4
import asyncio

from typing_extensions import Sequence
from typed_bingx import ApiError as ClientApiError
from typed_bingx import BadRequest as ClientBadRequest
from typed_bingx.swap.trade.place_order import LimitOrder
from typed_bingx.swap.trade.schemas import CancelledOrder, CancelledOrders, Order
from tribulnation.sdk.core import ApiError, OrderNotFound
from tribulnation.sdk.market import Order as SDKOrder
from tribulnation.sdk.market import OrderResponse, OrderState, Settings

from ..core import MISSING_LIMIT, Shared
from .trading import (
  REPEATED_CLIENT_ID,
  TIME_IN_FORCE,
  Terms,
  order_state,
  raise_first,
  sent,
)

FINAL = ('FILLED', 'CANCELLED', 'CANCELED', 'FAILED')
"""The statuses of an order that is done. One BingX does not document counts as open."""
PARTIAL = ('PARTIALLYFILLED', 'PARTIALLY_FILLED')
"""The statuses of a partly filled order, open or not: one whose rest was cancelled keeps
them."""
NOT_FOUND = 109421
"""The code of a lookup or cancel of an order BingX does not find."""
GONE = (NOT_FOUND, 101425)
"""Codes of a cancel of an order that is not open."""
GONE_WHEN_WORDED = (109400, 109500)
"""Codes that mean it only with the text `order not exist`."""
CANCEL_SIZE = 10
"""Most orders in one batch cancel."""
BATCHES_PER_SECOND = 5
"""How many batch cancels BingX allows in a second."""
REPLACES_PER_SECOND = 10
"""How many cancels of one order, and placements, BingX allows in a second."""
MISSING_PERIOD = 8 * 60
"""Seconds in which BingX counts missing orders. More than 20 block every lookup of the
account."""


def reduce_only(settings: Settings) -> bool:
  """The `reduce_only` setting.

  Raises:
    ValueError: There is another `bingx` setting, or it is no boolean.
  """
  given = settings.get('bingx', {})
  value = given.get('reduce_only', False)
  if set(given) - {'reduce_only'} or not isinstance(value, bool):
    raise ValueError(f'BingX perpetual orders only take `reduce_only`, got {given}')
  return value


def order_request(
  symbol: str, order: SDKOrder, terms: Terms, *, reduce_only: bool
) -> LimitOrder:
  """BingX's request for a perpetual order in one-way mode. One without a client order id
  gets a new one.

  Raises:
    ValueError: The client order id has capitals, which BingX would turn into lower case.
  """
  client_id = order.get('client_order_id')
  if client_id is not None and client_id != client_id.lower():
    raise ValueError(f'BingX client order ids have no capitals, got {client_id!r}')
  request = LimitOrder(
    symbol=symbol,
    type='LIMIT',
    side='BUY' if terms.qty > 0 else 'SELL',
    positionSide='BOTH',
    price=terms.price,
    quantity=abs(terms.qty),
    timeInForce=TIME_IN_FORCE[order['type']],
    clientOrderId=uuid4().hex if client_id is None else client_id,
  )
  if reduce_only:
    request['reduceOnly'] = True
  return request


async def place_order(shared: Shared, request: LimitOrder) -> OrderResponse:
  """Send a perpetual order, telling a refusal apart. Its fill is set when it is done."""
  tried = False

  async def send() -> OrderResponse:
    """One request."""
    nonlocal tried
    again, tried = tried, True
    reply = await sent(
      shared.client.swap.trade.place_order(request),
      unclear=(REPEATED_CLIENT_ID,),
      again=again,
    )
    placed = reply['order']
    return OrderResponse(
      id=str(placed['orderId']),
      filled_qty=placed.get('executedQty') if placed['status'] in FINAL else None,
      details=placed,
    )

  return await shared.call(send)


async def order_detail(shared: Shared, symbol: str, id: str) -> Order | None:
  """BingX's order, `None` when it does not find it."""

  async def fetch() -> Order | None:
    """One request."""
    try:
      found = await shared.client.swap.trade.order_detail(
        symbol=symbol, order_id=int(id)
      )
    except ClientBadRequest as exc:
      if exc.code != NOT_FOUND:
        raise
      shared.missing.times.append(asyncio.get_running_loop().time())
    else:
      return found['order']

  return await shared.call(fetch)


async def query_order(shared: Shared, symbol: str, id: str) -> OrderState | None:
  """Look an order up by id, open or done; `None` when BingX does not find it.

  A partly filled limit order is done when it is not among the open ones. It is then read
  again, since it may have filled in between.
  """
  row = await order_detail(shared, symbol, id)
  gone = False
  if row is not None and row['type'] == 'LIMIT' and row['status'] in PARTIAL:
    rows = await shared.swap_open_orders(symbol)
    gone = all(open['orderId'] != row['orderId'] for open in rows)
    if gone:
      row = await order_detail(shared, symbol, id)
  if row is not None:
    done = row['status'] in FINAL or gone
    return order_state(row, active=not done)


async def lookup(shared: Shared, symbol: str, id: str) -> OrderState | None:
  """`query_order` for placement calls. Also `None`, without asking, once `MISSING_LIMIT`
  orders of the account were missing within `MISSING_PERIOD`."""
  times = shared.missing.times
  async with shared.missing.slots:
    now = asyncio.get_running_loop().time()
    if len(times) < MISSING_LIMIT or now - times[0] >= MISSING_PERIOD:
      return await query_order(shared, symbol, id)


async def open_orders(shared: Shared, symbol: str) -> Sequence[OrderState]:
  """The account's resting limit orders of the contract."""
  rows = await shared.swap_open_orders(symbol)
  return [order_state(row, active=True) for row in rows]


def is_gone(code: object, message: str) -> bool:
  """Whether a failed cancel says that the order is not open."""
  return code in GONE or (
    code in GONE_WHEN_WORDED and 'order not exist' in message.lower()
  )


async def cancel_order(shared: Shared, symbol: str, id: str) -> CancelledOrder:
  """Cancel one order.

  Raises:
    OrderNotFound: The order is not open (filled, cancelled or unknown).
    ApiError: Another failure: the order may still rest.
  """

  async def send() -> CancelledOrder:
    """Send it, telling an order that is not open apart."""
    try:
      found = await shared.client.swap.trade.cancel_order(
        symbol=symbol, order_id=int(id)
      )
    except ClientApiError as exc:
      if is_gone(exc.code, str(exc)):
        raise OrderNotFound(*exc.args) from exc
      raise
    return found['order']

  return await shared.call(send)


async def cancel_orders(
  shared: Shared, symbol: str, ids: Sequence[str]
) -> Sequence[CancelledOrder]:
  """Cancel up to `CANCEL_SIZE` orders in one request.

  Raises:
    OrderNotFound: Some were not open, and nothing else failed.
    ApiError: Some failed otherwise, and may still rest.
  """
  found = await shared.call(
    lambda: shared.client.swap.trade.cancel_orders(
      symbol, order_id_list=[int(id) for id in ids]
    )
  )
  raise_first(failures(found))
  return found['success'] or []


async def cancel_open_orders(shared: Shared, symbol: str) -> CancelledOrders:
  """Cancel every open limit order of the contract, in one request. Without a symbol BingX
  would cancel those of the whole account.

  Raises:
    ApiError: BingX could not cancel some, which may still rest.
  """
  found = await shared.call(
    lambda: shared.client.swap.trade.cancel_all_orders(symbol, type='LIMIT')
  )
  raise_first([e for e in failures(found) if not isinstance(e, OrderNotFound)])
  return found


def failures(found: CancelledOrders) -> Sequence[ApiError]:
  """The orders a batch cancel failed on. BingX answers it with a success."""
  return [
    (OrderNotFound if is_gone(row['errorCode'], row['errorMessage']) else ApiError)(
      row['errorCode'], row['errorMessage'], row
    )
    for row in found['failed'] or []
  ]
