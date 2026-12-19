"""Order placement, cancellation and open-order reads for one product."""

from typing_extensions import Sequence
from decimal import Decimal
import uuid

from tribulnation.sdk.core import ApiError
from tribulnation.sdk.market import Order, OrderResponse, OrderState, Settings
from tribulnation.sdk.util import ceil2tick, fmt_num, to_decimal, trunc2tick

from typed_coinbase.schemas import (
  Order as PlacedOrder,
  LimitLimitGtcConfiguration,
  OrderConfiguration,
  SorLimitIocConfiguration,
)

from tribulnation.coinbase.core import wrap_exceptions
from .mixin import MarketMixin

ACTIVE_STATUSES = (
  'OPEN',
  'PENDING',
  'QUEUED',
  'CANCEL_QUEUED',
  'EDIT_QUEUED',
  'UNKNOWN_ORDER_STATUS',
)
"""Statuses of an order that may still fill. Queued cancels and edits have not taken
effect yet, and an unknown status proves nothing, so none of them reads as final."""


def parse_order(order: PlacedOrder) -> OrderState:
  """Map one Advanced Trade order onto an `OrderState`.

  `Order` carries no top-level original size -- it lives nested per order type inside
  `order_configuration` -- so the total is backed out of `filled_size` and
  `completion_percentage`, falling back to the filled size in the one case that ratio
  cannot cover: nothing filled yet.
  """
  sign = 1 if order['side'] == 'BUY' else -1
  filled = order.get('filled_size') or Decimal(0)
  completion = order['completion_percentage']
  qty = filled / (completion / 100) if completion else filled
  return OrderState(
    id=order['order_id'],
    price=order['average_filled_price'],
    qty=sign * qty,
    filled_qty=sign * filled,
    active=order['status'] in ACTIVE_STATUSES,
    details=order,
  )


async def open_orders(self: MarketMixin) -> Sequence[OrderState]:
  """Fetch the product's currently open orders, page by page."""
  paging = self.app.advanced_trade.http.orders.historical.batch_paged(
    product_ids=[self.product_id], order_status=['OPEN']
  )
  return [parse_order(order) for order in await paging.via(self.call_app)]


@wrap_exceptions
async def query_order(self: MarketMixin, id: str) -> OrderState | None:
  """Read one order of the product by id, finished ones too.

  `None` when Coinbase returns no order, or one on another product.
  """
  response = await self.call_app(
    lambda: self.app.advanced_trade.http.orders.historical.get(order_id=id)
  )
  order = response.get('order')
  if order is None or order['product_id'] != self.product_id:
    return None
  return parse_order(order)


def order_configuration(order: Order, tick_size: Decimal) -> OrderConfiguration:
  """Map an SDK order onto the Advanced Trade order configuration it asks for.

  `MARKET` is a smart-order-routed limit IOC (`sor_limit_ioc`) at the SDK price: it
  fills what it can at once, never worse than that price, and cancels the rest. The
  price is rounded onto `tick_size` in the protective direction: down for buys, up
  for sells. The rounding normalizes it (`87000.00` becomes `8.7E+4`), so it is
  rebuilt from its plain-notation string: typed-coinbase before 0.6.0 sends a
  `Decimal` as `str()` gives it.
  """
  qty = to_decimal(order['qty'])
  base_size = abs(qty)
  price = to_decimal(order['price'])
  if order['type'] == 'MARKET':
    rounded = trunc2tick(price, tick_size) if qty > 0 else ceil2tick(price, tick_size)
    limit_price = Decimal(fmt_num(rounded))
    market: SorLimitIocConfiguration = {
      'sor_limit_ioc': {'base_size': base_size, 'limit_price': limit_price}
    }
    return market
  limit: LimitLimitGtcConfiguration = {
    'limit_limit_gtc': {'base_size': base_size, 'limit_price': price}
  }
  if order['type'] == 'POST_ONLY':
    limit['limit_limit_gtc']['post_only'] = True
  return limit


@wrap_exceptions
async def place_order(
  self: MarketMixin, order: Order, *, settings: Settings = {}
) -> OrderResponse:
  """Place an order on the product.

  `LIMIT` rests (GTC), `POST_ONLY` sets `post_only`, and `MARKET` is a limit IOC at
  its price rounded protectively onto the product's price increment (see
  `order_configuration`). Coinbase reads no order settings, so none can make a
  `MARKET` order rest. Advanced Trade requires a client order id on every order, so
  a fresh UUID stands in when `order` carries none. Reusing an id does not place a
  second order: Coinbase answers with the order already placed under it.
  """
  client_order_id = order.get('client_order_id')
  if client_order_id is None:
    client_order_id = str(uuid.uuid4())
  product = await self.shared.load_product(self.product_id)
  tick_size = product.get('price_increment') or product['quote_increment']
  response = await self.app.advanced_trade.http.orders.create(
    client_order_id=client_order_id,
    product_id=self.product_id,
    side='BUY' if to_decimal(order['qty']) > 0 else 'SELL',
    order_configuration=order_configuration(order, tick_size),
  )
  # `create` returns a `CreateOrderSuccess | CreateOrderFailure` union discriminated by
  # the literal `success` field; compare against it explicitly, as plain truthiness
  # doesn't narrow a `TypedDict` union.
  if response['success'] is False:
    raise ApiError(f'Coinbase rejected the order: {response["error_response"]}')
  return OrderResponse(id=response['success_response']['order_id'], details=response)


@wrap_exceptions
async def cancel_order(self: MarketMixin, id: str, *, settings: Settings = {}):
  """Cancel one order on the product."""
  return await self.app.advanced_trade.http.orders.batch_cancel([id])
