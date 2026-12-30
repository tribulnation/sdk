"""Mapping between Bybit v5 payloads and the SDK's market types."""

from typing_extensions import Literal, Sequence
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from tribulnation.sdk.market import Book, Order, OrderState, Trade
from tribulnation.sdk.util import to_decimal
from typed_bybit.private.execution import ExecutionUpdate
from typed_bybit.schemas import OrderbookLevel
from typed_bybit.trade.create_order import CreateLimitOrderRequest
from typed_bybit.trade.open_orders import OpenOrder
from typed_bybit.trade.order_history import HistoricalOrder
from typed_bybit.trade.trade_history import Execution

Category = Literal['spot', 'linear']
"""The two Bybit v5 product categories this package maps onto SDK exchanges."""

FINAL_STATUSES = (
  'Rejected',
  'PartiallyFilledCanceled',
  'Filled',
  'Cancelled',
  'Deactivated',
)
"""Order statuses after which the order can no longer fill. Every other status, an
unknown one included (read with `validate=False`), counts as still working, so
confirmation never reads an order as final before Bybit says it is."""


def parse_book(
  bids: Sequence[OrderbookLevel],
  asks: Sequence[OrderbookLevel],
  *,
  time: datetime | None = None,
) -> Book:
  """Build a `Book` from Bybit's `b`/`a` level arrays."""
  return Book(
    bids=[Book.Entry(price, qty) for price, qty in bids],
    asks=[Book.Entry(price, qty) for price, qty in asks],
    time=time,
  )


def parse_order(order: 'OpenOrder | HistoricalOrder') -> OrderState:
  """Map one open or historical order onto an `OrderState`, signing quantities by side."""
  sign = 1 if order['side'] == 'Buy' else -1
  return OrderState(
    id=order['orderId'],
    price=order['price'],
    qty=sign * order['qty'],
    filled_qty=sign * order['cumExecQty'],
    active=order['orderStatus'] not in FINAL_STATUSES,
    details=order,
  )


def parse_execution(execution: 'Execution | ExecutionUpdate') -> Trade:
  """Map one execution onto a `Trade`, from either the REST endpoint or the stream.

  The two shapes agree on every field read here, sizes and fees included, so one
  mapping serves both.

  `execFee` is required and already a parsed `Decimal`, so it is read with no
  truthiness guard: a zero fee is a real fee, and 40 of the 55 spot fills on the
  account this was derived against carry exactly `0`.

  An order placed without an `orderLinkId` reports `""` (read as `None`) on linear;
  spot generates one.
  """
  qty = execution['execQty']
  return Trade(
    id=execution['execId'],
    order_id=execution['orderId'],
    client_order_id=execution['orderLinkId'] or None,
    price=execution['execPrice'],
    qty=qty if execution['side'] == 'Buy' else -qty,
    time=execution['execTime'],
    maker=execution['isMaker'],
    fee=Trade.Fee(amount=execution['execFee'], asset=execution['feeCurrency']),
    details=execution,
  )


def protective_price(price: Decimal, tick_size: Decimal, *, buy: bool) -> Decimal:
  """`price` on the tick grid, never worse: buys round down, sells round up."""
  rounding = ROUND_FLOOR if buy else ROUND_CEILING
  return (price / tick_size).to_integral_value(rounding=rounding) * tick_size


def order_request(
  category: Category, symbol: str, order: Order, *, tick_size: Decimal | None = None
) -> CreateLimitOrderRequest:
  """Build a Bybit order body from the SDK's signed-quantity `Order`.

  `'MARKET'` becomes an `IOC` limit order at `price` rounded protectively to
  `tick_size` (buys down, sells up), so it never rests and never fills worse than
  `price`; `'POST_ONLY'` becomes a `PostOnly` limit order, and `'LIMIT'` a `GTC` one.
  A `client_order_id` is sent as `orderLinkId`.

  Args:
    category: The order's product category.
    symbol: The symbol to trade.
    order: The order to place.
    tick_size: The symbol's price tick; required for a `'MARKET'` order.
  """
  qty = to_decimal(order['qty'])
  price = to_decimal(order['price'])
  side: Literal['Buy', 'Sell'] = 'Buy' if qty > 0 else 'Sell'
  time_in_force: Literal['IOC', 'PostOnly', 'GTC']
  if order['type'] == 'MARKET':
    if tick_size is None:
      raise ValueError('A MARKET order needs the symbol tick size')
    price = protective_price(price, tick_size, buy=qty > 0)
    time_in_force = 'IOC'
    price_text = f'{price.normalize():f}'
  else:
    time_in_force = 'PostOnly' if order['type'] == 'POST_ONLY' else 'GTC'
    price_text = f'{price:f}'
  request = CreateLimitOrderRequest(
    category=category,
    symbol=symbol,
    side=side,
    orderType='Limit',
    # Typed `str`, so sent as is: `str` would send a normalized 200 as `2E+2`.
    qty=f'{abs(qty):f}',
    price=price_text,
    timeInForce=time_in_force,
  )
  if (client_order_id := order.get('client_order_id')) is not None:
    request['orderLinkId'] = client_order_id
  return request
