"""Spot order placement, replacement, cancellation and lookup.

Every order carries a `client_order_id`. An order is sent at most once: when an error
leaves its outcome open, it is looked up by that ID instead.
"""

from contextlib import suppress
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import asyncio
import logging
from secrets import token_hex

from typing_extensions import Literal, Mapping, Sequence
from typed_bitstamp.market.markets import MarketInfo
from typed_bitstamp.orders.cancel_order import CanceledOrder
from typed_bitstamp.orders.order_status import OrderStatus
from typed_bitstamp.schemas import CanceledOrders, OpenOrder
from typed_core import exceptions
from tribulnation.sdk.core import (
  ApiError,
  MissingData,
  OrderNotFound,
  OrderRejected,
  ValidationError,
)
from tribulnation.sdk.market import Order, OrderResponse, OrderState
from tribulnation.sdk.util import ceil2tick, to_decimal, trunc2tick
from tribulnation.sdk.util.confirm import wait_final

from ..core import Shared, wrap_exceptions
from .common import spot_rules

log = logging.getLogger(__name__)

NOT_FOUND = '404.002'
"""The code for an order that does not exist."""
DUPLICATE_ID = '400.019'
"""The code for a `client_order_id` that exists already: the first order may be open."""
FINAL = frozenset({'Finished', 'Expired', 'Canceled'})
"""The states of an order that can no longer fill."""
MARKET_SUBTYPES = frozenset({1, 2, 7})
"""Bitstamp's own market orders, whose `order_created` event has no real price."""
TRADE = 2
"""The type of an order's transaction that is an execution."""
CLOCK_MARGIN = timedelta(minutes=1)
"""How far Bitstamp's clock may be behind; it also dates orders in whole seconds."""


def signed(amount: Decimal, side: Literal['0', '1', 0, 1]) -> Decimal:
  """An unsigned amount with the sign of its side: `0` buys and `1` sells."""
  return amount if side in ('0', 0) else -amount


def currency_amount(row: Mapping[str, object], currency: str) -> Decimal:
  """The amount in a field named after a currency, such as `btc`, which the client leaves
  as Bitstamp sends it.

  Raises:
    ValidationError: The row has no such field.
  """
  value = row.get(currency.lower())
  if value is None:
    raise ValidationError(f'Bitstamp row without an amount of {currency}')
  return Decimal(str(value))


def random_client_order_id() -> str:
  """A fresh client order ID: 32 random hex digits."""
  return token_hex(16)


def not_found(error: ApiError) -> bool:
  """Whether Bitstamp says that the order does not exist, by its code or, in a reply
  without one, by its text."""
  cause = error.__cause__
  return (
    isinstance(cause, exceptions.ApiError) and cause.code == NOT_FOUND
  ) or 'order not found' in str(error).lower()


def outcome_open(cause: BaseException | None) -> bool:
  """Whether an order may exist although sending it raised `cause`.

  It does not after a refusal with Bitstamp's own code, after a request that the client
  refused itself (the only `BadRequest` without a code), after one turned away for its key
  or its rate, or after one that never left. Any other error reply without a code can come
  from a proxy and proves nothing.
  """
  match cause:
    case exceptions.BadRequest() | exceptions.AuthError() | exceptions.RateLimited():
      return False
    case exceptions.NetworkError():
      return cause.sent is not False
    case _:
      return True


def parse_open_order(row: OpenOrder) -> OrderState:
  """A resting order. A triggered market order may have no price, which reads as zero."""
  return OrderState(
    id=row['id'],
    price=row.get('price') or Decimal(0),
    qty=signed(row['amount_at_create'], row['type']),
    filled_qty=signed(row['amount_at_create'] - row['amount'], row['type']),
    active=True,
    details=row,
  )


def executed(row: MarketInfo, status: OrderStatus) -> Decimal:
  """The unsigned base amount of an order's executions.

  Raises:
    ValidationError: The executions, or the base amount of one, are missing.
  """
  if 'transactions' not in status:
    raise ValidationError(f'Bitstamp order {status["id"]} without executions')
  return sum(
    (
      abs(currency_amount(execution, row['base_currency']))
      for execution in status['transactions']
      if execution['type'] == TRADE
    ),
    Decimal(0),
  )


async def open_orders(shared: Shared, name: str) -> Sequence[OrderState]:
  """The resting orders of one market."""
  symbol = (await shared.row(name, kind='spot'))['market_symbol']
  rows = await shared.call(lambda: shared.client.orders.market_open_orders(symbol))
  return [parse_open_order(row) for row in rows]


async def price_and_qty(shared: Shared, name: str, id: str) -> tuple[Decimal, Decimal]:
  """The price and the signed size that an order was placed with, which its status does
  not have: from the open orders or, once closed, from its `order_created` event. The
  price of a later event can be that of an execution.

  Raises:
    MissingData: Neither has the order, as can happen right after it was placed, resting
      or ended: the open orders can be 10 seconds old and the events come late (on a real
      account, none in the second an order was placed). Events cover the last 24 hours.
  """
  for order in await open_orders(shared, name):
    if order.id == id:
      return order.price, order.qty
  events = await shared.call(
    lambda: shared.client.orders.account_order_data(
      market=name, order_source='orderbook'
    )
  )
  for event in events:
    data = event['data']
    if (
      event['event'] == 'order_created'
      and data['id_str'] == id
      and data.get('order_subtype') not in MARKET_SUBTYPES
    ):
      return data['price_str'], signed(data['amount_at_create'], data['order_type'])
  raise MissingData(
    f'Bitstamp does not report the price of order {id}', market_id=name, field='price'
  )


async def query_order(shared: Shared, name: str, id: str) -> OrderState | None:
  """One order of one market, open or closed.

  Raises:
    MissingData: Bitstamp does not report the order's price, as can happen right after
      it was placed, resting or ended, and once closed, 24 hours after it was placed; or
      its executions and what remains do not add up to its size.
  """
  row = await shared.row(name, kind='spot')
  try:
    status = await shared.call(lambda: shared.client.orders.order_status({'id': id}))
  except ApiError as e:
    if not not_found(e):
      raise
  else:
    if status['market'] == name:
      price, qty = await price_and_qty(shared, name, id)
      filled = executed(row, status)
      if filled + status['amount_remaining'] != abs(qty):
        raise MissingData(
          f'The executions of Bitstamp order {id} do not add up',
          market_id=name,
          field='filled_qty',
        )
      return OrderState(
        id=id,
        price=price,
        qty=qty,
        filled_qty=signed(filled, status['type']),
        active=status['status'] not in FINAL,
        details=status,
      )


def qty_and_price(row: MarketInfo, order: Order) -> tuple[Decimal, Decimal]:
  """The signed size and the price to send. That of a `MARKET` order is rounded to the
  tick in the caller's favour: down for a buy, up for a sell.

  Raises:
    ValueError: The size is zero, not finite or has too many decimals, or the price is
      not finite, positive (also once rounded) and on the tick.
  """
  qty, price = to_decimal(order['qty']), to_decimal(order['price'])
  rules = spot_rules(row)
  if not qty.is_finite() or qty == 0 or qty % rules.step_size:
    raise ValueError(f'Invalid order quantity: {qty}')
  tick = rules.tick_size
  if order['type'] == 'MARKET' and price.is_finite():
    price = trunc2tick(price, tick) if qty > 0 else ceil2tick(price, tick)
  if not price.is_finite() or price <= 0 or price % tick:
    raise ValueError(f'Invalid order price: {order["price"]}')
  return qty, price


async def lookup(
  shared: Shared, name: str, *, qty: Decimal, client_order_id: str, since: datetime
) -> OrderStatus | None:
  """The order just sent, if one request finds it. Not through `shared.call`, which SDK
  retries would repeat.

  An older order with the same ID is not it. That is told by `datetime`, which for an
  order that ended is when it ended: one that ended just now would be taken for it, so
  callers must never use an ID twice.
  """
  with suppress(Exception):  # The error of the order matters, not that of the lookup.
    status = await shared.client.orders.order_status(
      {'client_order_id': client_order_id}
    )
    if (
      status['market'] == name
      and signed(abs(qty), status['type']) == qty
      and status['datetime'] >= since
    ):
      return status


async def place_order(
  shared: Shared,
  name: str,
  order: Order,
  *,
  confirm: timedelta | None = None,
) -> OrderResponse:
  """Place one order, sent at most once.

  Raises:
    ValueError: The size or the price is not valid; nothing is sent.
    OrderRejected: Bitstamp refused the order with an error code.
    BadRequest: The client refused the order before sending it, or the
      `client_order_id` exists already.
  """
  row = await shared.row(name, kind='spot')
  qty, price = qty_and_price(row, order)
  client_order_id = order.get('client_order_id') or random_client_order_id()
  since = datetime.now(timezone.utc) - CLOCK_MARGIN
  orders = shared.client.orders
  # Not through `shared.call`: SDK retries would send the order again.
  send = wrap_exceptions(orders.buy_limit if qty > 0 else orders.sell_limit)
  try:
    try:
      placed = await send(
        market_symbol=row['market_symbol'],
        price=price,
        amount=abs(qty),
        client_order_id=client_order_id,
        ioc_order=True if order['type'] == 'MARKET' else None,
        moc_order=True if order['type'] == 'POST_ONLY' else None,
      )
      response = OrderResponse(id=placed['id'], details=placed)
    except Exception as e:
      cause = e.__cause__  # The client's error: the SDK's has no `code` nor `sent`.
      if isinstance(cause, exceptions.BadRequest) and cause.code not in (
        None,
        DUPLICATE_ID,
      ):
        raise OrderRejected(*e.args) from cause
      if not outcome_open(cause):
        raise
      status = await lookup(
        shared, name, qty=qty, client_order_id=client_order_id, since=since
      )
      if status is None:
        log.warning('Bitstamp order %s on %s may exist', client_order_id, name)
        raise
      response = OrderResponse(id=str(status['id']), details=status)

    async def fill() -> Decimal | None:
      """The total fill, once the order is final and its executions add up."""
      status = await shared.call(lambda: orders.order_status({'id': response.id}))
      if status['status'] in FINAL:
        filled = executed(row, status)
        if filled + status['amount_remaining'] == abs(qty):
          return filled

    return await wait_final(response, fill, confirm)
  except asyncio.CancelledError:  # The caller would never learn the ID.
    log.warning('Bitstamp order %s on %s may exist', client_order_id, name)
    raise


async def replace_order(
  shared: Shared, name: str, id: str, order: Order
) -> OrderResponse:
  """Cancel an order, then place another.

  Raises:
    ValueError: As in `place_order`; nothing is cancelled.
    ApiError: Bitstamp has not cancelled `id` yet: `order` is not placed, or both could
      rest.
  """
  # What fails here must leave the old order in place.
  row = await shared.row(name, kind='spot')
  qty_and_price(row, order)
  with suppress(OrderNotFound):
    canceled = await cancel_order(shared, id)
    if canceled['status'] != 'Canceled':
      raise ApiError(f'Bitstamp has not cancelled order {id}: {canceled["status"]}')
  return await place_order(shared, name, order)


async def cancel_order(shared: Shared, id: str) -> CanceledOrder:
  """Cancel one order, of any market.

  Raises:
    OrderNotFound: Bitstamp says that the order does not exist.
  """
  try:
    return await shared.call(lambda: shared.client.orders.cancel_order({'id': id}))
  except ApiError as e:
    if not_found(e):
      raise OrderNotFound(*e.args) from e
    raise


async def cancel_open_orders(shared: Shared, name: str) -> CanceledOrders:
  """Cancel every order of one market. Not from the list of open orders, which can miss
  new ones.

  Raises:
    ApiError: Bitstamp left orders open.
  """
  symbol = (await shared.row(name, kind='spot'))['market_symbol']
  result = await shared.call(lambda: shared.client.orders.cancel_market_orders(symbol))
  if not result['success']:
    raise ApiError('Bitstamp left orders open', result)
  return result
