"""Order placement, cancellation and lookup, over `v1/trading/order`."""

from typing_extensions import TYPE_CHECKING, Sequence
from decimal import Decimal

from tribulnation.sdk.core import ValidationError
from tribulnation.sdk.market import Order, OrderResponse, OrderState, Rules, Settings
from tribulnation.sdk.util import fmt_num, to_decimal

from typed_bit2me.schemas import OrderResponse as Bit2MeOrder, OrderSide
from typed_bit2me.v1.trading.orders.create import (
  LimitOrderRequest,
  Request as OrderRequest,
)

from .rules import rules

if TYPE_CHECKING:
  from .mixin import MarketMixin

ORDERS_PAGE = 100
"""Orders per page. `v1/trading/order` caps a page at 100 and reports no total, so
the walk stops on the first short page."""


def parse_order(order: Bit2MeOrder) -> OrderState:
  """Map one Bit2Me order onto an `OrderState`."""
  id = order.get('id')
  if id is None:
    raise ValidationError('Bit2Me order is missing its id')
  size = order.get('orderAmount')
  if size is None:
    raise ValidationError(f'Bit2Me order {id} is missing its orderAmount')
  sign = 1 if order.get('side') == 'buy' else -1
  price = order.get('price')
  return OrderState(
    id=id,
    price=Decimal(str(price)) if price is not None else Decimal(0),
    qty=sign * Decimal(str(size)),
    filled_qty=sign * (filled_amount(order) or Decimal(0)),
    # A stop-limit order sits `inactive` until its stop price is reached: not yet in
    # the book, but not finished with either.
    active=order.get('status') in ('open', 'inactive'),
    details=order,
  )


def filled_amount(order: Bit2MeOrder) -> Decimal | None:
  """The order's unsigned fill: `filledAmount`, or the whole `orderAmount` of a `filled`
  order that omits it (both are optional in the schema); `None` when unknown."""
  if (filled := order.get('filledAmount')) is not None:
    return Decimal(str(filled))
  if order.get('status') == 'filled' and (size := order.get('orderAmount')) is not None:
    return Decimal(str(size))
  return None


FINAL_STATUSES = ('filled', 'cancelled')
"""Statuses an order never leaves: a reply carrying one is its final state."""


def protected_price(price: Decimal, *, buy: bool, rules: Rules) -> Decimal:
  """`price` on the tick grid, rounded so the bound never loosens: buys down, sells up.

  A market without a known tick size (`tick_size` 0) keeps `price` as given.
  """
  if not rules.tick_size:
    return price
  return rules.trunc_price(price) if buy else rules.ceil_price(price)


def dump_order(symbol: str, order: Order, rules: Rules) -> OrderRequest:
  """Map an SDK order onto Bit2Me's order request.

  `MARKET` becomes an immediate-or-cancel limit (`timeInForce: IOC`) at the SDK
  `price`, rounded to the tick in the protective direction: it takes what it can at
  that price or better and never rests. Bit2Me's native market order takes no price
  bound, so it is not used. A `client_order_id` is sent as `clientOrderId`.
  """
  qty = to_decimal(order['qty'])
  buy = qty > 0
  side: OrderSide = 'buy' if buy else 'sell'
  price = to_decimal(order['price'])
  match order['type']:
    case 'MARKET':
      price = protected_price(price, buy=buy, rules=rules)
    case 'LIMIT' | 'POST_ONLY':
      pass
    case _:
      raise ValidationError(f'Unknown order type: {order["type"]}')
  request: LimitOrderRequest = {
    'side': side,
    'symbol': symbol,
    'amount': fmt_num(abs(qty)),
    'orderType': 'limit',
    'price': fmt_num(price),
  }
  if order['type'] == 'MARKET':
    request['timeInForce'] = 'IOC'
  elif order['type'] == 'POST_ONLY':
    request['postOnly'] = True
  if (client_order_id := order.get('client_order_id')) is not None:
    request['clientOrderId'] = client_order_id
  return request


async def open_orders(self: 'MarketMixin') -> Sequence[OrderState]:
  """Fetch the market's currently open orders."""
  out: list[OrderState] = []
  offset = 0
  while True:
    current = offset
    page = await self.call_bit2me(
      lambda: self.client.v1.trading.orders.list(
        symbol=self.symbol, status='open', limit=ORDERS_PAGE, offset=current
      )
    )
    out.extend(parse_order(order) for order in page)
    offset += len(page)
    if len(page) < ORDERS_PAGE:
      return out


async def query_order(self: 'MarketMixin', id: str) -> OrderState | None:
  """Fetch one order by id, whatever its status: finished orders are found too."""
  order = await self.call_bit2me(lambda: self.client.v1.trading.orders.get(id))
  return parse_order(order)


def settled_fill(order: Bit2MeOrder) -> Decimal | None:
  """The order's unsigned fill when its status is final and the fill is known, else
  `None`, so the order is read (again) instead of confirmed as unfilled.

  Used for both the placement reply and each confirming read.
  """
  if order.get('status') in FINAL_STATUSES:
    return filled_amount(order)
  return None


async def place_order(
  self: 'MarketMixin', order: Order, *, settings: Settings = {}
) -> OrderResponse:
  """Place an order in the market.

  `filled_qty` is set only when the reply already shows the order `filled` or
  `cancelled`.
  """
  request = dump_order(self.symbol, order, await rules(self))
  placed = await self.call_bit2me(lambda: self.client.v1.trading.orders.create(request))
  id = placed.get('id')
  if id is None:
    raise ValidationError('Bit2Me order response is missing its id')
  return OrderResponse(id=id, details=placed, filled_qty=settled_fill(placed))


async def cancel_order(
  self: 'MarketMixin', id: str, *, settings: Settings = {}
) -> Bit2MeOrder:
  """Cancel an order in the market."""
  return await self.call_bit2me(lambda: self.client.v1.trading.orders.cancel(id))
