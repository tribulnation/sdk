from typing_extensions import Any, Literal, Sequence, cast
from decimal import Decimal

from typed_mexc.spot.http.account.open_orders import OpenOrder
from typed_mexc.spot.http.account.order import OrderStatus as MexcOrderStatus
from typed_mexc.spot.http.trade.cancel_order import CancelOrderResponse
from typed_mexc.spot.http.trade.place_order import LimitOrderRequest

from tribulnation.sdk.core import ApiError, ValidationError
from tribulnation.sdk.market import Order, OrderResponse, OrderState, Rules, Settings
from tribulnation.sdk.util import to_decimal

from tribulnation.mexc.core.exc import wrap_exceptions
from .mixin import MarketMixin
from .rules import rules

OrderStatus = Literal[
  'NEW', 'PARTIALLY_FILLED', 'FILLED', 'CANCELED', 'PARTIALLY_CANCELED'
]
OrderSide = Literal['BUY', 'SELL']

NOT_FOUND_CODES = frozenset({-2011, -2013})
"""MEXC codes answering that an order does not exist: `-2011` ("Unknown order sent",
in MEXC's spot error-code table) and `-2013` ("Order does not exist", reported for
order queries but absent from that table)."""


def _error_code(e: ApiError) -> int | None:
  """MEXC's embedded error code of an SDK `ApiError`: the `code` of the `{code, msg}`
  body it carries, whether MEXC answered with a 4xx or a success status."""
  for arg in e.args:
    if isinstance(arg, dict):
      code = cast(dict[str, Any], arg).get('code')
      if isinstance(code, int):
        return code


def _active(status: str) -> bool:
  match status:
    case 'NEW' | 'PARTIALLY_FILLED':
      return True
    case 'FILLED' | 'CANCELED' | 'PARTIALLY_CANCELED':
      return False
    case _:
      raise ValidationError(f'Unknown order status: {status}')


def _required(order: OpenOrder | MexcOrderStatus, key: str) -> str:
  value = order.get(key)  # type: ignore[call-overload]
  if value is None:
    raise ValidationError(f'Missing order field: {key}')
  return str(value)


def _parse_order(order: OpenOrder | MexcOrderStatus) -> OrderState:
  sign = 1 if _required(order, 'side') == 'BUY' else -1
  return OrderState(
    id=_required(order, 'orderId'),
    price=Decimal(_required(order, 'price')),
    qty=Decimal(_required(order, 'origQty')) * sign,
    filled_qty=Decimal(_required(order, 'executedQty')) * sign,
    active=_active(_required(order, 'status')),
    details=order,
  )


def _protected_price(order: Order, rules: Rules) -> Decimal:
  """The `MARKET` order's worst acceptable price on the tick grid, rounded so it never
  fills worse: down for a buy, up for a sell."""
  price = to_decimal(order['price'])
  if to_decimal(order['qty']) >= 0:
    return rules.trunc_price(price)
  else:
    return rules.ceil_price(price)


def _dump_order(
  symbol: str, order: Order, *, rules: Rules, recv_window: int | None
) -> LimitOrderRequest:
  """The spot `new-order` request placing `order`.

  `MARKET` is an `IMMEDIATE_OR_CANCEL` limit at its price rounded protectively, so it
  never rests nor fills worse than that price; `LIMIT` is `LIMIT` (GTC) and `POST_ONLY`
  is `LIMIT_MAKER`, both at the price as given.

  The price is not clamped into MEXC's `PERCENT_PRICE_BY_SIDE` band (`rules`'
  `rel_min_price`/`rel_max_price`, about 0.5% on BTCUSDT and ETHUSDT): the band is
  relative to MEXC's current price, which needs another request to read. A `MARKET`
  price outside it is refused, so the order does not trade.
  """
  signed_qty = to_decimal(order['qty'])
  side: OrderSide = 'BUY' if signed_qty >= 0 else 'SELL'
  qty = abs(signed_qty)
  request: LimitOrderRequest
  match order['type']:
    case 'MARKET':
      request = {
        'symbol': symbol,
        'side': side,
        'type': 'IMMEDIATE_OR_CANCEL',
        'quantity': qty,
        'price': _protected_price(order, rules),
      }
    case 'LIMIT':
      request = {
        'symbol': symbol,
        'side': side,
        'type': 'LIMIT',
        'quantity': qty,
        'price': to_decimal(order['price']),
      }
    case 'POST_ONLY':
      request = {
        'symbol': symbol,
        'side': side,
        'type': 'LIMIT_MAKER',
        'quantity': qty,
        'price': to_decimal(order['price']),
      }
    case _:
      raise ValidationError(f'Unknown order type: {order["type"]}')
  if recv_window is not None:
    request['recvWindow'] = recv_window
  if (client_order_id := order.get('client_order_id')) is not None:
    request['newClientOrderId'] = client_order_id
  return request


@wrap_exceptions
async def open_orders(self: MarketMixin) -> Sequence[OrderState]:
  orders = await self.client.spot.http.account.open_orders(
    symbol=self.instrument,
    recv_window=self.shared.recv_window,
    validate=self.shared.validate,
  )
  return [_parse_order(o) for o in orders]


@wrap_exceptions
async def query_order(self: MarketMixin, id: str) -> OrderState | None:
  """The state of order `id`, resting or done; `None` if MEXC does not know it."""
  try:
    order = await self.call_mexc(
      lambda: self.client.spot.http.account.order(
        symbol=self.instrument,
        order_id=id,
        recv_window=self.shared.recv_window,
        validate=self.shared.validate,
      )
    )
  except ApiError as e:
    if _error_code(e) in NOT_FOUND_CODES:
      return None
    raise
  return _parse_order(order)


@wrap_exceptions
async def place_order(
  self: MarketMixin, order: Order, *, settings: Settings = {}
) -> OrderResponse:
  """Place `order` (see `_dump_order`). MEXC answers before matching, without status
  or fill, so `filled_qty` is `None`; confirming polls `query_order`."""
  request = _dump_order(
    self.instrument,
    order,
    rules=await rules(self),
    recv_window=self.shared.recv_window,
  )
  r = await self.client.spot.http.trade.place_order(
    request, validate=self.shared.validate
  )
  return OrderResponse(id=str(r['orderId']), details=r)


@wrap_exceptions
async def cancel_order(
  self: MarketMixin, id: str, *, settings: Settings = {}
) -> CancelOrderResponse:
  return await self.client.spot.http.trade.cancel_order(
    symbol=self.instrument,
    order_id=id,
    recv_window=self.shared.recv_window,
    validate=self.shared.validate,
  )
