"""Order placement, replacement, cancellation and lookup.

The SDK order id is the venue's order id, `DDDDD:<26 hex>`, which the placing client
chooses: `place_order` sends the order's `client_order_id` as that id, or a fresh one.
Placement is asynchronous on the venue: the reply's `NEW` means the order was accepted,
not that it executed.

A native replace (`replace_limit`) amends a resting limit order in place: it keeps its
id, its side and its time in force, and takes a new price and quantity (mainnet,
2026-11-19: `{}` answered, then `orders.get` and the `orders` channel showed the same id
`NEW` at the new price, its `createdAt` unchanged).
"""

from decimal import Decimal
import asyncio

from typing_extensions import Any, Awaitable, Callable, Sequence, TypeVar
from typed_evedex.exchange.market.instruments import InstrumentInfo
from typed_evedex.schemas import NewOrder
from tribulnation.sdk.core import ApiError, BadRequest, OrderNotFound, OrderRejected
from tribulnation.sdk.market import Order, OrderResponse, OrderState
from tribulnation.sdk.util import to_decimal

from ..core import ORDER_ID, Shared, venue_label
from .common import parse_order

POST_ONLY_REFUSED = (
  'EVEDEX refuses post-only orders (`post_only_not_allowed_error` on mainnet and demo, '
  '2026-11-19)'
)
NOT_FOUND = 'order_not_found_error'
"""The label of a cancel or lookup of an order id the venue does not know."""
T = TypeVar('T')
MAX_BATCH_REPLACE = 50
"""Replacements one `replace_limit_batch` request takes."""


def on_grid(*, value: Decimal, step: Decimal, what: str, name: str):
  """Check `value` is a whole number of `step`s.

  Raises:
    ValueError: `value` is not a multiple of `step`.
  """
  if (value / step) != (value / step).to_integral_value():
    raise ValueError(f'EVEDEX {name}: {what} {value} is not a multiple of {step}')


def checked(instrument: InstrumentInfo, order: Order) -> tuple[Decimal, Decimal]:
  """The order's signed quantity and price, checked before signing.

  The client would round both half-up to 8 decimals and sign the result, so an
  off-grid value is refused here instead of being moved.

  Raises:
    ValueError: Zero size, a non-positive price, an off-grid price or size, or a
      client order id that is not a venue order id (`DDDDD:<26 hex>`).
  """
  name = instrument['name']
  qty, price = to_decimal(order['qty']), to_decimal(order['price'])
  if qty == 0:
    raise ValueError(f'EVEDEX {name}: an order needs a non-zero qty')
  if price <= 0:
    raise ValueError(f'EVEDEX {name}: an order needs a positive price, not {price}')
  on_grid(value=abs(qty), step=instrument['quantityIncrement'], what='qty', name=name)
  on_grid(value=price, step=instrument['priceIncrement'], what='price', name=name)
  client_id = order.get('client_order_id')
  if client_id is not None and not ORDER_ID.match(client_id):
    raise ValueError(
      f'EVEDEX client order ids are venue order ids (`DDDDD:<26 hex>`), not {client_id!r}'
    )
  return qty, price


async def place_order(
  shared: Shared, instrument: InstrumentInfo, order: Order, *, leverage: int
) -> OrderResponse:
  """Sign and send one limit order at the account's leverage on the instrument.

  `LIMIT` is good-till-cancelled and `MARKET` an immediate-or-cancel limit at `price`
  (the venue's own market order is sized in USD and bounded only by the instrument's
  slippage limit); a non-crossing IOC limit ends `CANCELLED`, nothing resting (mainnet,
  2026-11-19). The venue reports no execution at placement, so `filled_qty` is `None`.

  Raises:
    NotImplementedError: A `POST_ONLY` order: EVEDEX refuses `postOnly` with
      `post_only_not_allowed_error` (mainnet and demo, 2026-11-19).
    AuthError: The client has no wallet key.
    ValueError: See `checked`.
    OrderRejected: The venue refused the order: nothing rests. The stored positions
      answer is dropped, in case the leverage signed was stale.
  """
  kind = order['type']
  if kind == 'POST_ONLY':
    raise NotImplementedError(POST_ONLY_REFUSED)
  qty, price = checked(instrument, order)
  shared.require_wallet()
  client_id = order.get('client_order_id')

  async def send() -> NewOrder:
    """Place the order."""
    return await shared.client.exchange.orders.place_limit(
      instrument=instrument['name'],
      side='BUY' if qty > 0 else 'SELL',
      leverage=leverage,
      quantity=abs(qty),
      limit_price=price,
      time_in_force='IOC' if kind == 'MARKET' else None,
      id=client_id,
    )

  try:
    placed = await shared.call(send)
  except BadRequest as exc:
    shared.reads.forget(('positions',))
    raise OrderRejected(*exc.args) from exc
  if placed['status'] in ('REJECTED', 'ERROR'):
    shared.reads.forget(('positions',))
    raise OrderRejected(placed['status'], placed.get('rejectedReason'), placed)
  return OrderResponse(id=placed['id'], details=placed)


def amendable(current: OrderState, order: Order) -> bool:
  """Whether a native replace of `current` rests exactly `order`.

  It must be a `LIMIT` on `current`'s side (the venue's replace keeps both the side
  and the time in force), name no other client order id (the id is kept), and
  `current` must have filled nothing yet: whether the venue's `quantity` is the
  order's new total or what rests from now on is unverified, and both agree only
  for an unfilled order.
  """
  client_id = order.get('client_order_id')
  return (
    order['type'] == 'LIMIT'
    and (to_decimal(order['qty']) > 0) == (current.qty > 0)
    and client_id in (None, current.id)
    and current.filled_qty == 0
  )


def gone(id: str) -> OrderNotFound:
  """The error of a replace of an order that no longer rests."""
  return OrderNotFound(f'EVEDEX order {id} does not rest: filled, cancelled or unknown')


async def replace_order(
  shared: Shared, instrument: InstrumentInfo, id: str, order: Order
) -> OrderResponse:
  """Amend resting limit order `id` in place (`replace_limit`) to `order`'s price and
  size: one signed request, with `id` kept.

  The caller checks `amendable` first. The venue answers `{}`, so `filled_qty` is
  `None` and `details` is that answer.

  Raises:
    AuthError: The client has no wallet key.
    ValueError: See `checked`; nothing is sent.
    OrderNotFound: The venue does not know `id` (`order_not_found_error`): it filled
      or was cancelled; nothing rests in its place.
    BadRequest: Any other refusal; `id` may still rest at its old price and size.
  """
  qty, price = checked(instrument, order)
  shared.require_wallet()
  try:
    return OrderResponse(
      id=id,
      details=await shared.call(
        lambda: shared.client.exchange.orders.replace_limit(
          id, quantity=abs(qty), limit_price=price
        )
      ),
    )
  except BadRequest as exc:
    if venue_label(exc) == NOT_FOUND:
      raise gone(id) from exc
    raise


async def replace_orders(
  shared: Shared, instrument: InstrumentInfo, entries: Sequence[tuple[str, Order]]
) -> list[OrderResponse | Exception]:
  """Amend resting limit orders of one instrument in place, up to `MAX_BATCH_REPLACE`
  per `replace_limit_batch` request; one result per entry, in order.

  The caller checks `amendable` for each. An entry the venue reports failed with
  `Order not found` is `OrderNotFound`; any other failure is an `ApiError`, its order
  possibly still resting at its old terms. An error of a whole request is every one of
  its entries' result; an entry the venue's answer leaves out is an `ApiError`.

  Raises:
    AuthError: The client has no wallet key.
    ValueError: An entry fails `checked`; nothing is sent.
  """
  checked_entries = [(id, *checked(instrument, order)) for id, order in entries]
  shared.require_wallet()
  results: list[OrderResponse | Exception] = []
  for start in range(0, len(checked_entries), MAX_BATCH_REPLACE):
    chunk = checked_entries[start : start + MAX_BATCH_REPLACE]
    try:
      reply = await shared.call(
        lambda chunk=chunk: shared.client.exchange.orders.replace_limit_batch(
          instrument['name'],
          orders=[
            {'orderId': id, 'quantity': abs(qty), 'limitPrice': price}
            for id, qty, price in chunk
          ],
        )
      )
    except Exception as exc:
      results += [exc] * len(chunk)
    else:
      outcomes = {row['orderId']: row for row in reply}
      for id, _, _ in chunk:
        row = outcomes.get(id)
        if row is None:
          results.append(ApiError(f'EVEDEX batch replace: no outcome for {id}', reply))
        elif row.get('success', False):
          results.append(OrderResponse(id=id, details=row))
        elif 'not found' in (row.get('failReason') or '').lower():
          results.append(gone(id))
        else:
          results.append(ApiError(row.get('failReason'), row))
  return results


async def replace_many(
  shared: Shared,
  name: str,
  entries: Sequence[tuple[str, Order]],
  *,
  default: Callable[[str, Order], Awaitable[OrderResponse]],
) -> list[OrderResponse | Exception]:
  """Replace several resting orders of instrument `name`: one result per entry, in
  order, the response or its error.

  `POST_ONLY` entries (`NotImplementedError`) and entries failing `checked`
  (`ValueError`) are refused before any request; the others' ids are looked up
  concurrently. One no longer resting is `OrderNotFound`, the `amendable` ones go
  through `replace_orders`, and the rest through `default` (cancel then place). A
  failed lookup is its entry's result.
  """

  async def attempt(call: Callable[[], Awaitable[T]]) -> T | Exception:
    """`call`'s result, or its error."""
    try:
      return await call()
    except Exception as exc:
      return exc

  instrument = await attempt(lambda: shared.instrument(name))
  if isinstance(instrument, Exception):
    return [instrument] * len(entries)
  results: dict[int, OrderResponse | Exception] = {}
  valid: list[int] = []
  for i, (_, order) in enumerate(entries):
    if order['type'] == 'POST_ONLY':
      results[i] = NotImplementedError(POST_ONLY_REFUSED)
    else:
      try:
        checked(instrument, order)
        valid.append(i)
      except ValueError as exc:
        results[i] = exc
  states = await asyncio.gather(
    *[attempt(lambda id=entries[i][0]: query_order(shared, name, id)) for i in valid]
  )
  native: list[int] = []
  others: list[int] = []
  for i, state in zip(valid, states):
    id, order = entries[i]
    if isinstance(state, Exception):
      results[i] = state
    elif state is None or not state.active:
      results[i] = gone(id)
    elif amendable(state, order):
      native.append(i)
    else:
      others.append(i)
  if native:
    amended = await attempt(
      lambda: replace_orders(shared, instrument, [entries[i] for i in native])
    )
    if isinstance(amended, Exception):
      results.update((i, amended) for i in native)
    else:
      results.update(zip(native, amended))
  fallbacks = await asyncio.gather(
    *[attempt(lambda e=entries[i]: default(*e)) for i in others]
  )
  results.update(zip(others, fallbacks))
  return [results[i] for i in range(len(entries))]


async def cancel_order(shared: Shared, id: str) -> Any:
  """Cancel one order; an order filled before the cancel is processed stays filled.

  Raises:
    AuthError: The client is public.
    OrderNotFound: The venue does not know the id.
  """
  shared.require_account()
  try:
    return await shared.call(lambda: shared.client.exchange.orders.cancel(id))
  except BadRequest as exc:
    if venue_label(exc) == NOT_FOUND:
      raise OrderNotFound(*exc.args) from exc
    raise


async def cancel_open_orders(shared: Shared, instrument: str) -> Any:
  """Cancel every open order of the account on the instrument, in one request.

  Raises:
    AuthError: The client is public.
  """
  shared.require_account()
  return await shared.call(
    lambda: shared.client.exchange.orders.cancel_by_instrument(instrument)
  )


async def query_order(shared: Shared, instrument: str, id: str) -> OrderState | None:
  """Look an order up by id, open or closed; `None` when the venue does not know it or
  it belongs to another instrument."""
  shared.require_account()
  try:
    found = await shared.call(lambda: shared.client.exchange.orders.get(id))
  except BadRequest as exc:
    if venue_label(exc) != NOT_FOUND:
      raise
  else:
    if found['instrument'] == instrument:
      return parse_order(found)


async def open_orders(shared: Shared, instrument: str) -> Sequence[OrderState]:
  """The account's open orders on the instrument (`orders.opened`, every instrument in
  one reply)."""
  shared.require_account()
  rows = await shared.call(shared.client.exchange.orders.opened)
  return [parse_order(o) for o in rows if o['instrument'] == instrument]
