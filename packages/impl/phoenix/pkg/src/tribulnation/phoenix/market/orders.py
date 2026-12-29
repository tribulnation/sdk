"""Placing, cancelling and looking up orders, by what their transactions did."""

from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4
import asyncio
import re
import time

from typed_phoenix import (
  Instruction,
  OrderPlaced,
  OrderReduced,
  OrderRejected as RejectedEvent,
  OrderResidualDiscarded,
  OtherEvent,
  Receipt,
  TradeSummary,
)
from typed_phoenix.core.instructions import trader_account
from typed_phoenix.exchange.get import Exchange
from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  Error,
  NetworkError,
  NotSupported,
  OrderNotFound,
  OrderRejected,
)
from tribulnation.sdk.market import Order, OrderResponse, OrderState, Settings
from tribulnation.sdk.util import to_decimal

from ..core import MARKETS_TTL, Settings as PhoenixSettings, Shared, settings_adapter
from ..sender import EXPIRED, KEEP, Deadline, Sent, Terms, out_of_time
from . import account, history
from .common import order_id, parse_id

BATCH = 20
"""Cancels in one transaction. Phoenix runs out of memory at about 28 that are gone."""
MARKET_VALID_FOR = timedelta(seconds=10)
CLIENT_ORDER_ID = re.compile(r'[0-9a-f]{32}')
ANY_AGE = timedelta.max
"""How old the market list of a cancel may be while Phoenix does not answer: at worst, for a
symbol listed again since, it cancels nothing."""


def random_client_order_id() -> str:
  """A fresh client order id."""
  return uuid4().hex


def client_number(client_order_id: str) -> int:
  """The number that an order carries, and its events repeat, for a client order id.

  Raises:
    ValueError: It is not 32 lowercase hexadecimal digits; or all are zeros, which to
      Phoenix is none.
  """
  if CLIENT_ORDER_ID.fullmatch(client_order_id):
    if number := int.from_bytes(bytes.fromhex(client_order_id), 'little'):
      return number
  raise ValueError(
    f'{client_order_id!r}: a Phoenix client order id is 32 lowercase hexadecimal digits, '
    'not all zeros'
  )


def own_settings(settings: Settings) -> PhoenixSettings:
  """What `settings['phoenix']` asks for.

  Raises:
    ValueError: It has another key or a wrong value: left out, an order meant only to close
      a position could open one.
  """
  return settings_adapter.validate_python(settings.get('phoenix', {}))


def terms_of(symbol: str, order: Order, settings: PhoenixSettings) -> Terms:
  """What an order asks for: a copy, which changing the order later does not change.

  Raises:
    BadRequest: The type is none of the three, the size is zero, or the price is not
      positive.
  """
  if order['type'] not in ('LIMIT', 'POST_ONLY', 'MARKET'):
    raise BadRequest(f'Not an order type of Phoenix: {order["type"]!r}')
  qty, price = to_decimal(order['qty']), to_decimal(order['price'])
  if not qty.is_finite() or not price.is_finite() or qty == 0 or price <= 0:
    raise BadRequest(f'A Phoenix order needs a size and a positive price: {order}')
  return Terms(
    symbol=symbol,
    type=order['type'],
    qty=qty,
    price=price,
    reduce_only=settings.get('reduce_only', False),
    valid_for=settings.get(
      'valid_for', MARKET_VALID_FOR if order['type'] == 'MARKET' else None
    ),
  )


def build(
  shared: Shared,
  exchange: Exchange,
  terms: Terms,
  *,
  client_order_id: str,
  deadline: Deadline | None = None,
) -> Instruction:
  """The instruction of an order: Phoenix's market order with a worst price for `MARKET`,
  its limit order for the rest. Needs no network.

  Raises:
    BadRequest: The size or the price is off its step, the client order id is not valid, or
      Phoenix no longer lists the market.
    NotSupported: The market takes isolated positions only.
  """
  for row in exchange['markets']:
    if row['symbol'] == terms.symbol and row['isolatedOnly']:
      raise NotSupported(f'Phoenix {terms.symbol} takes isolated positions only')
  side = 'bid' if terms.qty > 0 else 'ask'
  orders = shared.client.contract.orders
  last_valid_slot = None if deadline is None else deadline.slot
  try:
    if terms.type == 'MARKET':
      return orders.place_market(
        exchange,
        terms.symbol,
        side=side,
        size=abs(terms.qty),
        price=terms.price,
        reduce_only=terms.reduce_only,
        last_valid_slot=last_valid_slot,
        client_id=client_number(client_order_id),
      )
    else:
      return orders.place_limit(
        exchange,
        terms.symbol,
        side=side,
        size=abs(terms.qty),
        price=terms.price,
        post_only='reject' if terms.type == 'POST_ONLY' else None,
        reduce_only=terms.reduce_only,
        last_valid_slot=last_valid_slot,
        client_id=client_number(client_order_id),
      )
  except ValueError as exc:
    raise BadRequest(str(exc)) from exc


def unread(receipt: Receipt, *names: str) -> bool:
  """Whether a transaction may have logged one of these events without it being read: as after
  a change of Phoenix's program, or from a node that leaves the events out."""
  events = [event for logged in receipt.events for event in logged]
  return receipt.error is None and (
    not events
    or any(isinstance(e, OtherEvent) and e.name in (*names, 'Unknown') for e in events)
  )


def unreadable(signature: str) -> ApiError:
  """The error for an order whose events `unread`."""
  return ApiError(
    f'{signature} landed, but its events cannot be read: the order may rest or have filled'
  )


def outcome(shared: Shared, order: Sent, receipt: Receipt) -> OrderResponse | Error:
  """What an order did, from the events of its transaction; or an error, when they prove
  that it placed nothing.

  The transaction can match another trader's resting orders and hold that trader's summary
  too: only the account's own count, and only what repeats the order's client id.

  Raises:
    ApiError: This version cannot read the events: the order may rest or have filled.
  """
  signature, events = order.signed.signature, receipt.events[0]
  if unread(receipt, 'OrderPlaced', 'OrderRejected', 'TradeSummary'):
    raise unreadable(signature)
  own = trader_account(shared.require_address())
  number = client_number(order.client_order_id)
  filled = sum(
    (e.size for e in events if isinstance(e, TradeSummary) and e.trader == own),
    Decimal(0),
  )
  for event in events:
    if isinstance(event, OrderPlaced) and event.client_id == number:
      id = order_id(event.price, event.sequence)
      return OrderResponse(id=id, filled_qty=filled, details=receipt)
  # In its last slot an order can still fill, but no longer rests.
  late = order.deadline is not None and receipt.slot >= order.deadline.slot
  if filled or (order.terms.type == 'MARKET' and not late):
    return OrderResponse(id=signature, filled_qty=filled, details=receipt)
  for event in events:
    if isinstance(event, RejectedEvent | OrderResidualDiscarded):
      if event.client_id == number:
        return OrderRejected(f'{signature} placed nothing: {event.reason}')
  if late:
    return NetworkError(f'{signature} landed too late: nothing was done')
  return ApiError(
    f'{signature} landed and Phoenix placed nothing, without a reason: nothing rests or '
    'filled'
  )


async def settle(shared: Shared, order: Sent) -> OrderResponse | Error:
  """Follow an order whose outcome is open until it is known, and note it.

  Raises:
    NetworkError: It is still unknown.
  """
  new, order.followed = not order.followed, True
  try:
    landed = await shared.sender.land(order.signed, new=new)
  except NetworkError as exc:
    raise NetworkError(
      f'{exc.args[0]}. To find out, place the same order again with the '
      f'client_order_id {order.client_order_id}'
    ) from exc
  if isinstance(landed, Receipt):
    result = outcome(shared, order, landed)
  elif landed != EXPIRED:
    result = landed
  elif time.monotonic() - order.signed_at <= KEEP:
    result = out_of_time(order.signed)
  else:
    raise NetworkError(
      f'Outcome unknown: transaction {order.signed.signature} was signed over a day ago, '
      'and the node may have dropped the block it landed in'
    )
  shared.sender.settle(order, result)
  return result


async def follow(shared: Shared, order: Sent) -> OrderResponse:
  """What a signed order did, once it is known. Calls for the same one wait for one another
  and get the same answer."""
  async with order.lock:
    result = await settle(shared, order) if order.result is None else order.result
  if isinstance(result, Error):
    raise result
  else:
    return result


async def place_order(
  shared: Shared, symbol: str, order: Order, *, settings: Settings
) -> OrderResponse:
  """Place an order and wait until it lands. Phoenix takes a client order id twice, so one
  that was used here gives the first order and never sends a second."""
  shared.require_key()
  own = own_settings(settings)
  terms = terms_of(symbol, order, own)
  if (key := order.get('client_order_id')) is None:
    key = random_client_order_id()
  if (sent := shared.sender.sent.get(key)) is None:
    exchange = await shared.order_exchange(max_age=MARKETS_TTL)
    deadline = None
    if terms.valid_for is not None:
      deadline = await shared.sender.deadline(terms.valid_for)
    built = build(shared, exchange, terms, client_order_id=key, deadline=deadline)
    signed = await shared.sender.sign(
      built, priority_fee=own.get('priority_fee'), deadline=deadline
    )
    # Two calls with one id can both get here.
    sent = shared.sender.remember(
      Sent(client_order_id=key, terms=terms, signed=signed, deadline=deadline)
    )
  if sent.terms != terms:
    raise BadRequest(f'Client order id {key} is already of another order')
  return await follow(shared, sent)


async def check_new(shared: Shared, symbol: str, order: Order, *, settings: Settings):
  """Check all of an order that can be checked before it is sent.

  Raises:
    BadRequest: It is not valid, or its client order id was used.
    NotSupported: The market takes isolated positions only.
    ValueError: The settings are not Phoenix's.
  """
  shared.require_key()
  terms = terms_of(symbol, order, own_settings(settings))
  key = order.get('client_order_id')
  build(
    shared,
    await shared.order_exchange(max_age=MARKETS_TTL),
    terms,
    client_order_id=random_client_order_id() if key is None else key,
  )
  if key in shared.sender.sent:
    raise BadRequest(f'Client order id {key} is already of another order')


def placed_in(
  receipt: Receipt, symbol: str, *, signature: str
) -> tuple[Decimal, int] | None:
  """The price and sequence number of the order that a transaction left resting.

  Raises:
    ApiError: This version cannot read the events: one may rest.
  """
  for events in receipt.events:
    for event in events:
      if isinstance(event, OrderPlaced) and event.symbol == symbol:
        return event.price, event.sequence
  if unread(receipt, 'OrderPlaced'):
    raise unreadable(signature)


async def cancel_orders(
  shared: Shared, symbol: str, ids: Sequence[str], *, settings: Settings
) -> Sequence[Receipt]:
  """Cancel orders by id, following every transaction to its end. Phoenix skips an order
  that is not there, so only the event of its cancel proves one.

  Raises:
    ValueError: An id or the settings are not Phoenix's. Nothing is sent.
    OrderNotFound: Some do not rest, in the message; the others are cancelled.
    ApiError: Some still rest, in the message; the others are cancelled.
    NetworkError: Some may still rest, in the message; the others are cancelled.
  """
  shared.require_key()
  fee = own_settings(settings).get('priority_fee')
  found = {id: parse_id(id) for id in ids}
  failures = list[BaseException]()
  for id, order in found.items():
    if order is None:
      try:
        found[id] = placed_in(await shared.sender.receipt(id), symbol, signature=id)
      except Error as exc:
        failures.append(exc)
  resting = [order for order in found.values() if order is not None]
  cancels = list[Instruction]()
  if resting:
    exchange = await shared.order_exchange(max_age=ANY_AGE)
    cancels = [
      shared.client.contract.orders.cancel(exchange, symbol, resting[i : i + BATCH])
      for i in range(0, len(resting), BATCH)
    ]
  results = await asyncio.gather(
    *[shared.sender.run(cancel, priority_fee=fee) for cancel in cancels],
    return_exceptions=True,
  )
  receipts = [result for result in results if isinstance(result, Receipt)]
  failures += [result for result in results if isinstance(result, BaseException)]
  cancelled = {
    (event.price, event.sequence)
    for receipt in receipts
    for event in receipt.events[0]
    if isinstance(event, OrderReduced)
  }
  missing = [id for id, order in found.items() if order not in cancelled]
  # A cancel of an order that is not there logs nothing, which is not unread.
  if missing and any(any(r.events) and unread(r, 'OrderModified') for r in receipts):
    failures.append(ApiError('the events of a cancel cannot be read'))
  if failures:
    unknown = any(isinstance(failure, NetworkError) for failure in failures)
    kind = NetworkError if unknown else ApiError
    reasons = '; '.join(map(str, failures))
    raise kind(f'Phoenix {symbol}: not proven cancelled: {missing}: {reasons}')
  elif missing:
    raise OrderNotFound(f'Phoenix {symbol}: no such resting orders: {missing}')
  return receipts


async def cancel_open_orders(
  shared: Shared, symbol: str, *, settings: Settings
) -> Receipt:
  """Cancel every resting order of the account in the market, in one transaction."""
  shared.require_key()
  fee = own_settings(settings).get('priority_fee')
  exchange = await shared.order_exchange(max_age=ANY_AGE)
  cancel = shared.client.contract.orders.cancel_all(exchange, symbol)
  return await shared.sender.run(cancel, priority_fee=fee)


async def query_order(shared: Shared, symbol: str, id: str) -> OrderState | None:
  """An order, by the id it rests or rested under, or by the signature of its transaction.

  Raises:
    ValueError: The id is not one of Phoenix's.
    AuthError: It is a signature, and there is no node.
    NetworkError: It is a signature that the node does not know.
    ApiError: It is a signature whose events cannot be read.
  """
  if parse_id(id) is None:
    receipt = await shared.sender.receipt(id)
    if (placed := placed_in(receipt, symbol, signature=id)) is None:
      return never_rested(shared, symbol, id, receipt)
    id = order_id(*placed)
  # Resting orders first: one that ends between both reads is then in the second.
  for order in await account.open_orders(shared, symbol):
    if order.id == id:
      return order
  return await history.ended_order(shared, symbol, id)


def never_rested(
  shared: Shared, symbol: str, signature: str, receipt: Receipt
) -> OrderState | None:
  """The final state of an order that never rested. The receipt does not say its size and
  price, so only one that was sent here has it."""
  order = shared.sender.found.get(signature)
  if order is not None and order.terms.symbol == symbol and receipt.error is None:
    result = outcome(shared, order, receipt)
    if isinstance(result, OrderResponse):
      return OrderState(
        id=signature,
        price=order.terms.price,
        qty=order.terms.qty,
        filled_qty=(result.filled_qty or Decimal(0)).copy_sign(order.terms.qty),
        active=False,
        details=receipt,
      )
