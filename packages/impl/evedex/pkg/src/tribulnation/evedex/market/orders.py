"""Order placement, replacement, cancellation and lookup.

The SDK order id is the venue's order id, `DDDDD:<26 hex>`, which the placing client
chooses: `place_order` sends the order's `client_order_id` as that id, or a fresh one.
Placement is asynchronous on the venue: the reply's `NEW` means the order was accepted,
not that it executed, and for 0.1 to 0.2 s after it a lookup of the order answers
`order_not_found_error` (demo, 2026-12-01), so `query_order` looks a just-placed order
up again until it shows (`core.UNSEEN_FOR`).

A `LIMIT` order is good-till-cancelled unless `settings['evedex']['time_in_force']`
says otherwise, despite the venue's docs saying the API cannot change it: on demo
(2026-12-01) an `IOC` limit priced away from the book went `NEW`, then `CANCELLED`
within 0.4 s with nothing resting, one a tick above the best bid ended `CANCELLED` too,
and a crossing one filled at the best ask, bounded by its limit.

A native replace (`replace_limit`) amends a resting limit order in place: it keeps its
id, its side and its time in force, and takes a new price and quantity (mainnet,
2026-11-19: `{}` answered, then `orders.get` and the `orders` channel showed the same id
`NEW` at the new price, its `createdAt` unchanged).
"""

from decimal import Decimal
import asyncio
import logging

from typing_extensions import Any, Awaitable, Callable, Sequence, TypeVar
from typed_evedex.exchange.market.instruments import InstrumentInfo
from typed_evedex.schemas import NewOrder, OrderDetails
from tribulnation.sdk.core import ApiError, BadRequest, OrderNotFound, OrderRejected
from tribulnation.sdk.market import Order, OrderResponse, OrderState
from tribulnation.sdk.util import to_decimal

from ..core import ORDER_ID, Shared, venue_label
from . import account
from .common import FINAL, Settings, parse_order

log = logging.getLogger(__name__)

POST_ONLY_REFUSED = (
  'EVEDEX refuses post-only orders (`post_only_not_allowed_error` on mainnet and demo, '
  '2026-11-19)'
)
NOT_FOUND = 'order_not_found_error'
"""The label of a cancel or lookup of an order id the venue does not know."""
T = TypeVar('T')
MAX_BATCH_REPLACE = 50
"""Replacements one `replace_limit_batch` request takes."""
LOOKUP_RETRY = 0.05
"""Seconds between lookups of a just-placed order the venue does not know yet."""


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


def placement_fill(placed: NewOrder) -> Decimal | None:
  """What an order filled, unsigned as `OrderResponse.filled_qty` is, when the placement
  reply already shows it done executing; `None` while it may still fill (`INTENTION`,
  `NEW`, `PARTIALLY_FILLED`)."""
  if placed['status'] in FINAL:
    return placed['quantity'] - placed['unFilledQuantity']


async def place_order(
  shared: Shared,
  instrument: InstrumentInfo,
  order: Order,
  *,
  leverage: int,
  settings: Settings = {},
) -> OrderResponse:
  """Sign and send one limit order at the account's leverage on the instrument.

  `LIMIT` is good-till-cancelled, or `settings['time_in_force']`, and `MARKET` an
  immediate-or-cancel limit at `price` (the venue's own market order is sized in USD and
  bounded only by the instrument's slippage limit); a non-crossing IOC limit ends
  `CANCELLED`, nothing resting (mainnet, 2026-11-19; demo, 2026-12-01). The venue
  executes orders after accepting them, so `filled_qty` is `None` unless the reply
  already shows the order done (`FILLED`, `CANCELLED` or `EXPIRED`).

  Raises:
    NotImplementedError: A `POST_ONLY` order: EVEDEX refuses `postOnly` with
      `post_only_not_allowed_error` (mainnet and demo, 2026-11-19).
    AuthError: The client has no wallet key.
    ValueError: See `checked`; or `time_in_force` is set on a `MARKET` order.
    OrderRejected: The venue refused the order, or its reply shows it done with
      nothing filled: nothing rests. On a refusal the stored positions answer is
      dropped, in case the leverage signed was stale (see `refused`).
    RateLimited: The venue refused the request for its rate limit (`core.translate`);
      not an `OrderRejected`. Whether the order was placed is not known: look it up
      by its client order id, when one was given.
  """
  kind = order['type']
  if kind == 'POST_ONLY':
    raise NotImplementedError(POST_ONLY_REFUSED)
  time_in_force = settings.get('time_in_force')
  if time_in_force is not None and kind != 'LIMIT':
    raise ValueError(f'EVEDEX time_in_force applies to LIMIT orders only, not {kind}')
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
      time_in_force='IOC' if kind == 'MARKET' else time_in_force,
      id=client_id,
    )

  try:
    placed = await shared.call(send)
  except BadRequest as exc:
    refused(shared, instrument['name'], leverage, exc.args)
    raise OrderRejected(*exc.args) from exc
  if placed['status'] in ('REJECTED', 'ERROR'):
    refused(shared, instrument['name'], leverage, (placed.get('rejectedReason'),))
    raise OrderRejected(placed['status'], placed.get('rejectedReason'), placed)
  shared.placements.placed(placed['id'])
  filled = placement_fill(placed)
  if filled == 0:
    raise OrderRejected(f'EVEDEX order {placed["id"]} ended {placed["status"]}', placed)
  return OrderResponse(id=placed['id'], details=placed, filled_qty=filled)


def refused(shared: Shared, name: str, leverage: int, reason: Sequence[Any]):
  """Forget what a refused order may have signed wrongly: the stored positions answer,
  and the instrument's leverage target when the refusal names leverage (e.g. the target
  is above a leverage-tier limit the position grew into), logged so a refusal loop on
  it is visible. The venue's leverage refusal codes are unverified: the match is on
  the word `leverage` in the reason."""
  shared.reads.forget(('positions',))
  text = ' '.join(str(r) for r in reason).lower()
  if 'leverage' in text and shared.leverage_targets.get(name) == leverage:
    log.warning(
      'EVEDEX %s: order at leverage %s refused (%s); target dropped, orders sign the '
      'venue setting until set_leverage is called again',
      name,
      leverage,
      text,
    )
    account.drop_target(shared, name)


def amendable(id: str, order: Order, settings: Settings = {}) -> bool:
  """Whether `order` can amend order `id` in place: a `LIMIT` asking no time in force
  but good-till-cancelled (the venue's replace keeps the order's) and naming no client
  order id but `id` (the id is kept).

  The caller guarantees what this cannot see without a lookup: `order` is on `id`'s
  side (the venue's quantity is unsigned and the side is kept) and `id` has filled
  nothing (whether the venue's `quantity` is the new total or what rests from now on
  is unverified; both agree only for an unfilled order).
  """
  return (
    order['type'] == 'LIMIT'
    and settings.get('time_in_force', 'GTC') == 'GTC'
    and order.get('client_order_id') in (None, id)
  )


def gone(id: str) -> OrderNotFound:
  """The error of a replace of an order that no longer rests."""
  return OrderNotFound(f'EVEDEX order {id} does not rest: filled, cancelled or unknown')


async def replace_order(
  shared: Shared, instrument: InstrumentInfo, id: str, order: Order
) -> OrderResponse:
  """Amend resting limit order `id` in place (`replace_limit`) to `order`'s price and
  size: one signed request, with `id` kept.

  The caller checks `amendable` first, and guarantees `order` is on `id`'s side and
  `id` has filled nothing. The venue answers `{}`, so `filled_qty` is
  `None` and `details` is that answer.

  Raises:
    AuthError: The client has no wallet key.
    ValueError: See `checked`; nothing is sent.
    OrderNotFound: The venue does not know `id` (`order_not_found_error`): it filled
      or was cancelled; nothing rests in its place.
    RateLimited: The venue refused the request for its rate limit; `id` may still rest
      at its old price and size.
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

  The caller checks `amendable` for each, with its preconditions. An entry the venue reports failed with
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
  default: Callable[[str, Order], Awaitable[OrderResponse]],
  settings: Settings = {},
) -> list[OrderResponse | Exception]:
  """Replace several resting orders of instrument `name`, with no lookup: one result
  per entry, in order, the response or its error.

  `POST_ONLY` entries (`NotImplementedError`) and entries failing `checked`
  (`ValueError`) are refused before any request; the `amendable` ones (under
  `settings`) go through
  `replace_orders`, and the rest through `default` (cancel then place).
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
  native: list[int] = []
  others: list[int] = []
  for i, (id, order) in enumerate(entries):
    if order['type'] == 'POST_ONLY':
      results[i] = NotImplementedError(POST_ONLY_REFUSED)
    else:
      try:
        checked(instrument, order)
        (native if amendable(id, order, settings) else others).append(i)
      except ValueError as exc:
        results[i] = exc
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
    RateLimited: The venue refused the request for its rate limit; the order may
      still rest.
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


async def fetch_order(shared: Shared, id: str) -> OrderDetails | None:
  """The venue's record of order `id`; `None` when the venue does not know it.

  An order this client placed less than `core.UNSEEN_FOR` ago is looked up again every
  `LOOKUP_RETRY` until the venue knows it or that time has passed: the venue answers
  `order_not_found_error` for a moment after accepting an order.
  """
  while True:
    try:
      return await shared.call(lambda: shared.client.exchange.orders.get(id))
    except BadRequest as exc:
      if venue_label(exc) != NOT_FOUND:
        raise
      elif shared.placements.unseen(id):
        await asyncio.sleep(LOOKUP_RETRY)
      else:
        break


async def query_order(shared: Shared, instrument: str, id: str) -> OrderState | None:
  """Look an order up by id, open or closed; `None` when the venue does not know it or
  it belongs to another instrument. A just-placed order is waited for (`fetch_order`).
  An immediate-or-cancel order ends `CANCELLED` (or `FILLED`), inactive, with what it
  filled in `filled_qty`."""
  shared.require_account()
  found = await fetch_order(shared, id)
  if found is not None and found['instrument'] == instrument:
    return parse_order(found)


async def open_orders(shared: Shared, instrument: str) -> Sequence[OrderState]:
  """The account's open orders on the instrument (`orders.opened`, every instrument in
  one reply)."""
  shared.require_account()
  rows = await shared.call(shared.client.exchange.orders.opened)
  return [parse_order(o) for o in rows if o['instrument'] == instrument]
