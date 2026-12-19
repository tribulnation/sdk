"""Order placement, cancellation, replacement and lookup.

The SDK order id is the order's digest, the id Nado queries and cancels by. A
`client_order_id` is sent as the order's `id`, an integer the venue echoes on order
queries and fill events but does not keep unique.
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from typing_extensions import Any, Mapping, Sequence
from typed_nado import order_appendix
from typed_nado.core.appendix import ORDER_TYPES as APPENDIX_CODES, OrderType
from typed_nado import schemas
from typed_nado.schemas import PlaceOrderRequest, Symbol
from tribulnation.sdk.core import BadRequest, OrderNotFound, OrderRejected
from tribulnation.sdk.market import Order, OrderResponse, OrderState, Settings
from tribulnation.sdk.market._confirm import wait_final
from tribulnation.sdk.util import ceil2tick, to_decimal, trunc2tick

from ..core import CLIENT_ORDER_IDS, GTC_EXPIRATION, Shared, to_x18, x18
from .common import parse_archived_order, parse_open_order

NOT_FOUND = 2020
"""`gateway.order` for a digest no longer on the book (filled, cancelled or unknown)."""
ORDER_TYPES: Mapping[str, OrderType] = {
  'LIMIT': 'default',
  'POST_ONLY': 'post_only',
  'MARKET': 'ioc',
}
"""The appendix order type of each SDK order type: Nado has no market order, so
`MARKET` is an immediate-or-cancel limit at the SDK `price`, the worst acceptable."""
TYPE_SHIFT = 9
"""The appendix's order type is the 2-bit field at bits 9-10 (`typed_nado.core.appendix`
packs it at `<< 9` and has no decoder)."""
IMMEDIATE = (APPENDIX_CODES['ioc'], APPENDIX_CODES['fok'])
"""The appendix codes of `ioc` and `fok`, the order types that never rest."""
CONFIRM_FIRST = timedelta(milliseconds=200)
"""Confirmation's first read: a filled order is only known once the archive has
indexed it."""
CONFIRM_CAP = timedelta(seconds=1)
"""Confirmation reads at most once a second once it has waited a while: the archive
can take longer to index a fill, and every read is a request."""


def spot_leverage(symbol: Symbol, settings: Settings) -> bool | None:
  """Whether the order may borrow: never on spot, unless `{'nado': {'spot_leverage':
  True}}` says so; perpetual orders send nothing (the venue's default)."""
  if symbol['type'] == 'spot':
    return settings.get('nado', {}).get('spot_leverage', False)


def client_id(order: Order) -> int | None:
  """The order's `client_order_id` as the venue's integer `id`.

  Raises:
    ValueError: It is not a decimal integer in `[0, 2^63)`, the range
      `random_client_order_id` draws from.
  """
  if (raw := order.get('client_order_id')) is not None:
    try:
      value = int(raw)
    except ValueError:
      raise ValueError(f'Nado client order ids are integers, got {raw!r}') from None
    if not 0 <= value < CLIENT_ORDER_IDS:
      raise ValueError(f'Nado client order ids are below 2^63, got {raw!r}')
    return value


def order_type(order: Order, settings: Settings) -> OrderType:
  """The appendix order type: the SDK type's, or `{'nado': {'time_in_force': ...}}`'s.

  Raises:
    ValueError: A `POST_ONLY` order has a `time_in_force`.
  """
  tif = settings.get('nado', {}).get('time_in_force')
  if tif is None:
    return ORDER_TYPES[order['type']]
  elif order['type'] == 'POST_ONLY':
    raise ValueError(f'A POST_ONLY order cannot be {tif!r}')
  else:
    return tif


def nado_order(order: Order, settings: Settings = {}) -> schemas.Order:
  """The signed order struct for an SDK order: a limit at `price`, expiring with
  `GTC_EXPIRATION`, with the appendix of its type (or `time_in_force`) and reduce-only
  under `{'nado': {'reduce_only': True}}`.

  Raises:
    ValueError: The quantity is zero or not finite, the price is not positive, or a
      `POST_ONLY` order has a `time_in_force`.
  """
  qty = to_decimal(order['qty'])
  price = to_decimal(order['price'])
  if not qty.is_finite() or not qty:
    raise ValueError('Order quantity must be finite and nonzero')
  if not price.is_finite() or price <= 0:
    raise ValueError('Order price must be finite and positive')
  return {
    'priceX18': to_x18(price),
    'amount': to_x18(qty),
    'expiration': GTC_EXPIRATION,
    'appendix': order_appendix(
      order_type(order, settings),
      reduce_only=settings.get('nado', {}).get('reduce_only', False),
    ),
  }


def on_tick(symbol: Symbol, order: Order) -> Order:
  """The order, a `MARKET` one with its price rounded protectively to the tick (a buy
  down, a sell up), as the venue refuses an off-tick price; others unchanged."""
  if order['type'] != 'MARKET':
    return order
  tick = x18(symbol['price_increment_x18'])
  price = to_decimal(order['price'])
  qty = to_decimal(order['qty'])
  if not price.is_finite() or not qty.is_finite():
    return order
  rounded = trunc2tick if qty > 0 else ceil2tick
  return {**order, 'price': rounded(price, tick)}


def place_request(
  symbol: Symbol, order: Order, settings: Settings
) -> PlaceOrderRequest:
  """One `place_orders`/`cancel_and_place` entry for an SDK order, a `MARKET` price
  rounded protectively to the tick (`on_tick`)."""
  request: PlaceOrderRequest = {
    'product_id': symbol['product_id'],
    'order': nado_order(on_tick(symbol, order), settings),
  }
  if (borrow := spot_leverage(symbol, settings)) is not None:
    request['spot_leverage'] = borrow
  if (id := client_id(order)) is not None:
    request['id'] = id
  return request


def rejected(exc: BadRequest) -> OrderRejected:
  """The `OrderRejected` for a coded refusal.

  The sequencer validates an order synchronously and answers with an error code
  before the order exists (`2000` off-tick price, `2094` below the minimum notional,
  `2056` an IOC that does not cross, health and post-only checks, ...): a coded
  `BadRequest` from a placement is always a refusal.
  """
  return OrderRejected(*exc.args)


def coded(exc: BadRequest) -> bool:
  """Whether a `BadRequest` carries the venue's error code (`(code, message, body)`)."""
  return len(exc.args) == 3 and isinstance(exc.args[0], int)


async def place_order(
  shared: Shared, symbol: Symbol, order: Order, settings: Settings
) -> OrderResponse:
  """Sign and send one order; its digest is the SDK id.

  Raises:
    AuthError: The client has no key to sign with.
    OrderRejected: The venue refused the order.
  """
  shared.require_signer()
  request = place_request(symbol, order, settings)
  try:
    reply = await shared.call(lambda: shared.client.gateway.place_order(**request))
  except BadRequest as exc:
    if coded(exc):
      raise rejected(exc) from exc
    raise
  return OrderResponse(id=reply['digest'], details=reply)


async def place_orders(
  shared: Shared, symbol: Symbol, orders: Sequence[Order], settings: Settings
) -> list[OrderResponse | Exception]:
  """Sign every order and send them in one `place_orders`, processed independently.

  An order the venue refused comes back as `OrderRejected` with the venue's message;
  an order that could not be built (a bad quantity, price or client id) as its
  `ValueError`, and is not sent. The venue validates the whole batch first, so one
  invalid order refuses every order sent with it: each comes back as that
  `OrderRejected`. Any other failure of the request (a network error, an uncoded
  refusal) is each sent order's result too, as ADR 0059 asks of `place_orders`: whether
  they rest is then unknown.

  Raises:
    AuthError: The client has no key to sign with.
  """
  shared.require_signer()
  results: list[OrderResponse | Exception | None] = []
  requests: list[PlaceOrderRequest] = []
  for order in orders:
    try:
      requests.append(place_request(symbol, order, settings))
      results.append(None)
    except ValueError as exc:
      results.append(exc)
  if not requests:
    return [r for r in results if r is not None]
  try:
    replies = await shared.call(lambda: shared.client.gateway.place_orders(requests))
  except Exception as exc:
    # The sequencer validates the whole batch before placing any of it: one off-tick
    # order refused all three of a batch, and none rested (mainnet, 2026-11-17).
    failure = rejected(exc) if isinstance(exc, BadRequest) and coded(exc) else exc
    return [failure if r is None else r for r in results]
  sent = iter(replies)
  out: list[OrderResponse | Exception] = []
  for result in results:
    if result is not None:
      out.append(result)
      continue
    reply = next(sent)
    if reply['digest'] is not None:
      out.append(OrderResponse(id=reply['digest'], details=reply))
    else:
      out.append(OrderRejected(None, reply['error'] or 'refused', reply))
  return out


async def cancel_orders(shared: Shared, product_id: int, ids: Sequence[str]) -> Any:
  """Cancel by digest, in one signed `Cancellation`; the reply lists what was removed."""
  shared.require_signer()
  return await shared.call(
    lambda: shared.client.gateway.cancel_orders(
      {'productIds': [product_id] * len(ids), 'digests': list(ids)}
    )
  )


async def cancel_order(shared: Shared, product_id: int, id: str) -> Any:
  """Cancel one order by digest.

  Raises:
    OrderNotFound: The venue removed nothing: the digest is no longer on the book
      (filled, cancelled or unknown). Nado answers such a cancel with an empty
      `cancelled_orders` rather than an error (mainnet, 2026-11-17).
  """
  reply = await cancel_orders(shared, product_id, [id])
  if not any(o['digest'] == id for o in reply['cancelled_orders']):
    raise OrderNotFound(None, f'Nado order {id} is not on the book', reply)
  return reply


async def cancel_open_orders(shared: Shared, product_id: int) -> Any:
  """The venue's cancel-all (`CancellationProducts`), scoped to the product."""
  shared.require_signer()
  return await shared.call(
    lambda: shared.client.gateway.cancel_product_orders({'productIds': [product_id]})
  )


async def replace_order(
  shared: Shared, symbol: Symbol, id: str, order: Order, settings: Settings
) -> OrderResponse:
  """Cancel `id` and place `order` atomically (`cancel_and_place`): the new order loses
  `id`'s queue priority.

  The two legs succeed or fail together: when the venue refuses `order`, `id` keeps
  resting (an off-tick replacement left the original on the book, mainnet,
  2026-11-17), so the refusal is the venue's `BadRequest`, never `OrderRejected`
  (which would mean `id` is gone).

  Raises:
    AuthError: The client has no key to sign with.
    BadRequest: The venue refused the replacement; `id` still rests.
  """
  shared.require_signer()
  request = place_request(symbol, order, settings)
  reply = await shared.call(
    lambda: shared.client.gateway.cancel_and_place(
      {'productIds': [symbol['product_id']], 'digests': [id]}, place_order=request
    )
  )
  return OrderResponse(id=reply['digest'], details=reply)


async def open_orders(shared: Shared, product_id: int) -> Sequence[OrderState]:
  """The subaccount's resting orders on the product."""
  sender = shared.require_sender()
  reply = await shared.call(
    lambda: shared.client.gateway.subaccount_orders(sender, product_id=product_id)
  )
  return [parse_open_order(o) for o in reply['orders']]


async def archived_order(shared: Shared, product_id: int, id: str) -> OrderState | None:
  """An order by digest from the archive, which indexes only orders that filled at
  least once; `None` for any other, or one on another product or subaccount."""
  sender = shared.require_sender()
  archived = await shared.call(lambda: shared.client.archive.orders(digests=[id]))
  for row in archived['orders']:
    if row['product_id'] == product_id and row['subaccount'].lower() == sender.lower():
      return parse_archived_order(row)


async def query_order(shared: Shared, product_id: int, id: str) -> OrderState | None:
  """An order by digest: from the book while it rests, else from the archive, which
  indexes only orders that filled at least once.

  An order cancelled without any fill, an unknown digest, or one on another product or
  subaccount is `None`.
  """
  sender = shared.require_sender()
  try:
    o = await shared.call(lambda: shared.client.gateway.order(product_id, digest=id))
  except BadRequest as exc:
    if not exc.args or exc.args[0] != NOT_FOUND:
      raise
  else:
    return parse_open_order(o) if o['sender'].lower() == sender.lower() else None
  return await archived_order(shared, product_id, id)


def immediate(state: OrderState) -> bool:
  """Whether an archived order was `ioc` or `fok`, by its appendix: it never rested,
  so every fill it got came from its own submission."""
  appendix = int(state.details['appendix'])
  return ((appendix >> TYPE_SHIFT) & 3) in IMMEDIATE


async def final_fill(
  shared: Shared, product_id: int, order: Order, id: str
) -> Decimal | None:
  """One confirmation read: the order's total unsigned fill once Nado proves it final,
  else `None`.

  A `MARKET` order never rests, so only the archive is read. The archive is the only
  record of a finished order and lists one only once it has indexed a fill: a missing
  order is not read as unfilled, since it may not be indexed yet (an IOC that crossed
  nothing was refused at placement). An archived `ioc` or `fok` order filled only in
  its own submission, so its row is its total; a resting order's row is final only
  once fully filled, as a later fill may not be indexed yet.
  """
  if order['type'] == 'MARKET':
    state = await archived_order(shared, product_id, id)
  else:
    state = await query_order(shared, product_id, id)
  if (
    state is not None
    and not state.active
    and (immediate(state) or state.filled_qty == state.qty)
  ):
    return abs(state.filled_qty)


async def confirmed(
  shared: Shared,
  product_id: int,
  order: Order,
  response: OrderResponse,
  timeout: timedelta,
) -> OrderResponse:
  """`response` with the order's final fill, polling `final_fill` for up to `timeout`;
  `filled_qty` is `None` if it is not final in time."""
  fill = await wait_final(
    response.id,
    lambda: final_fill(shared, product_id, order, response.id),
    timeout,
    first=CONFIRM_FIRST,
    cap=CONFIRM_CAP,
  )
  return replace(response, filled_qty=fill)
