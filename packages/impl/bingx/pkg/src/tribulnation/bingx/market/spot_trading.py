"""The requests of spot orders, over what `trading` shares."""

from uuid import uuid4
import re

from typing_extensions import Sequence
from typed_bingx import BadRequest as ClientBadRequest
from typed_bingx.spot.trade.cancel_all_orders import CancelAllOrdersResponse
from typed_bingx.spot.trade.order_detail import SpotOrderDetail
from typed_bingx.spot.trade.place_order import LimitOrder
from typed_bingx.spot.trade.schemas import SpotCancelledOrder
from tribulnation.sdk.core import OrderNotFound
from tribulnation.sdk.market import Order, OrderResponse, OrderState

from ..core import Shared
from .trading import REPEATED_CLIENT_ID, TIME_IN_FORCE, Terms, order_state, sent

FINAL = ('FILLED', 'CANCELED', 'EXPIRED', 'FAILED')
"""The statuses of an order that is done. One BingX does not document counts as open."""
CATCH_ALL = (100400, 100421)
"""Refusals for many reasons. BingX documents no code for a repeated client order id on
spot, so it may be one of these."""
NOT_FOUND = 100404
"""The code of a lookup of an order BingX does not find."""
GONE = re.compile(
  r'filled or cancell?ed already|not exist or cancell?ed or filled', re.IGNORECASE
)
"""How BingX words, with a `CATCH_ALL` code, that the order to cancel is not open."""
CANCELS_PER_SECOND = 5
"""How many spot cancels BingX allows in a second."""


def order_request(symbol: str, order: Order, terms: Terms) -> LimitOrder:
  """BingX's request for a spot order. One without a client order id gets a new one."""
  client_id = order.get('client_order_id')
  return LimitOrder(
    symbol=symbol,
    type='LIMIT',
    side='BUY' if terms.qty > 0 else 'SELL',
    price=terms.price,
    quantity=abs(terms.qty),
    timeInForce=TIME_IN_FORCE[order['type']],
    newClientOrderId=uuid4().hex if client_id is None else client_id,
  )


async def place_order(
  shared: Shared, request: LimitOrder, own_id: bool
) -> OrderResponse:
  """Send a spot order, telling a refusal apart. Its fill is set when it is done.

  An SDK retry sends the same client order id again, which the first try may have used.
  """
  used = own_id

  async def send() -> OrderResponse:
    """One request."""
    nonlocal used
    unclear = (REPEATED_CLIENT_ID, *CATCH_ALL) if used else (REPEATED_CLIENT_ID,)
    used = True
    placed = await sent(shared.client.spot.trade.place_order(request), unclear=unclear)
    return OrderResponse(
      id=str(placed['orderId']),
      filled_qty=placed['executedQty'] if placed['status'] in FINAL else None,
      details=placed,
    )

  return await shared.call(send)


async def cancel_order(shared: Shared, symbol: str, id: str) -> SpotCancelledOrder:
  """Cancel one order.

  Raises:
    OrderNotFound: The order is not open (filled, cancelled or unknown).
    BadRequest: BingX refused the cancel for another reason.
  """

  async def send() -> SpotCancelledOrder:
    """Send it, telling an order that is not open apart."""
    try:
      return await shared.client.spot.trade.cancel_order(
        symbol=symbol, order_id=int(id)
      )
    except ClientBadRequest as exc:
      if exc.code in CATCH_ALL and GONE.search(str(exc)):
        raise OrderNotFound(*exc.args) from exc
      raise

  return await shared.call(send)


async def cancel_open_orders(shared: Shared, symbol: str) -> CancelAllOrdersResponse:
  """Cancel every open order of the pair, in one request. Without a symbol BingX would
  cancel those of the whole account."""
  return await shared.call(lambda: shared.client.spot.trade.cancel_all_orders(symbol))


async def query_order(shared: Shared, symbol: str, id: str) -> OrderState | None:
  """Look an order up by id, open or done; `None` when BingX does not find it."""

  async def fetch() -> SpotOrderDetail | None:
    """The order, or `None` for one that is not found."""
    try:
      return await shared.client.spot.trade.order_detail(
        symbol=symbol, order_id=int(id)
      )
    except ClientBadRequest as exc:
      if exc.code != NOT_FOUND:
        raise

  row = await shared.call(fetch)
  if row is not None:
    return order_state(row, active=row['status'] not in FINAL)


async def open_orders(shared: Shared, symbol: str) -> Sequence[OrderState]:
  """The account's resting limit orders of the pair; stop and trigger orders are left
  out."""
  found = await shared.call(lambda: shared.client.spot.trade.open_orders(symbol))
  return [
    order_state(row, active=row['status'] not in FINAL)
    for row in found['orders']
    if row['type'] == 'LIMIT'
  ]
