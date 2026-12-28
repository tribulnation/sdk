"""Order placement, cancellation and lookup. Order ids are Variational's UUIDs.

Placement only accepts an order; the venue executes it afterwards, whole or not at all.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import timedelta
from decimal import Decimal
from time import monotonic
import asyncio
import logging

from typing_extensions import TypeVar
from typed_variational import ApiError as ClientApiError
from typed_variational import BadRequest as ClientBadRequest
from typed_variational.orders.cancel_batch import CanceledOrders
from typed_variational.orders.place import LimitOrder
from typed_variational.schemas import Order as OrderRow
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  BadRequest,
  Error,
  OrderNotFound,
  OrderRejected,
  RateLimited,
)
from tribulnation.sdk.market import Order, OrderResponse, OrderState, Settings
from tribulnation.sdk.util import to_decimal, wait_final

from ..core import Shared
from .common import signed

log = logging.getLogger(__name__)
T = TypeVar('T')

REFUSED = (AuthError, OrderRejected, BadRequest, RateLimited)
"""Failures of a placement that placed nothing."""
FINAL = ('filled', 'rejected', 'canceled')
"""Statuses of an order that is over. Any other, new ones included, may still fill."""
OVER = ('order_filled', 'order_rejected')
"""Codes of a cancel that came too late."""
NOT_PLACED = (
  'service_unavailable',
  'market_status_unavailable',
  'risk_check_unavailable',
  'quote_unavailable',
)
"""Codes of a 503 that say the order was not placed."""
PAUSE = 1.0
"""Seconds before the second request of a kind about an order; then it doubles."""
SLOWEST = 8.0
"""The longest pause between the reads that confirm a `LIMIT` order."""
FILL_READS = 2
"""Reads a `MARKET` order gets to fill, one per `PAUSE`, before it is cancelled."""
CANCEL_TRIES = 3
"""Cancels sent until one is answered."""
FINAL_READS = 4
"""Reads after the cancel until the order is over: it may be executing."""


def reduce_only(settings: Settings) -> bool:
  """Whether `settings['variational']` asks for a reduce-only order.

  Raises:
    ValueError: It has another key, or a value that is not a bool: left out, an order
      meant only to close a position could open one.
  """
  venue = settings.get('variational', {})
  if not isinstance(venue, Mapping):
    raise ValueError(f'Variational settings must be a mapping, got {venue!r}')
  value = venue.get('reduce_only', False)
  if set(venue) - {'reduce_only'} or not isinstance(value, bool):
    raise ValueError(f'Variational orders only take a bool `reduce_only`, got {venue}')
  return value


def order_request(symbol: str, order: Order, *, settings: Settings) -> LimitOrder:
  """Variational's request for an SDK order: always a limit order, which the venue never
  fills at a worse price than its own.

  Not its market order: that one is bounded by a distance from the mark price, which
  can move before it fills.

  Raises:
    NotImplementedError: The order is `POST_ONLY`.
    ValueError: See `reduce_only`.
  """
  if order['type'] == 'POST_ONLY':
    raise NotImplementedError('Variational has no post-only orders')
  qty = to_decimal(order['qty'])
  return LimitOrder(
    type='limit',
    symbol=symbol,
    side='buy' if qty > 0 else 'sell',
    size=abs(qty),
    price=to_decimal(order['price']),
    trigger_by='quote',
    max_slippage=None,
    reduce_only=reduce_only(settings),
  )


async def send(shared: Shared, request: LimitOrder, client_id: str) -> OrderRow:
  """Place an order under a client id, once; the reply is the order as accepted.

  Raises:
    AuthError: The client has no API key, or it may not trade.
    OrderRejected: Variational refused the order: nothing rests.
    BadRequest: The client order id was already used, so the earlier order may rest; or
      the order is invalid and was not sent.
    RateLimited: Variational did not take the request, or it was not sent.
    ApiError: The outcome is unknown: this order may rest or fill.
  """

  async def place() -> OrderRow:
    """Place it, telling the venue's refusals apart. One without a code is the client's
    own, for an invalid order it did not send."""
    try:
      reply = await shared.client.orders.place(
        {**request, 'client_order_id': client_id}
      )
    except ClientBadRequest as exc:
      if exc.code in (None, 'duplicate_client_order_id'):
        raise
      raise OrderRejected(*exc.args) from exc
    except ClientApiError as exc:
      if exc.code in NOT_PLACED:
        shared.limit.note(exc)  # `Shared.request` does not see the translated one.
        raise OrderRejected(*exc.args) from exc
      raise
    if not reply['placed']:
      raise ApiError('Variational accepted the order without naming it')
    return reply['placed'][0]

  try:
    return await shared.request(place)
  except REFUSED:
    raise
  except Error as exc:
    raise ApiError(
      f'Variational order with client id {client_id} may rest or fill', *exc.args
    ) from exc


def response(row: OrderRow) -> OrderResponse:
  """The placement answer for an order: its fill once it is over, else `None`.

  Raises:
    OrderRejected: The venue rejected it while executing it: nothing filled.
  """
  if row['status'] == 'rejected':
    raise OrderRejected(f'Variational: {row.get("reason")}', row)
  return OrderResponse(
    id=row['order_id'],
    details=row,
    filled_qty=filled(row) if is_over(row) else None,
  )


def is_over(row: OrderRow) -> bool:
  """Whether the order can no longer fill."""
  return row['status'] in FINAL


async def read_order(shared: Shared, client_id: str) -> OrderRow:
  """The order now, whatever its status.

  Raises:
    ApiError: The venue does not list it.
  """
  page = await shared.request(
    lambda: shared.client.orders.list(client_order_id=client_id)
  )
  if not page['results']:
    raise ApiError('Variational does not list the order')
  return page['results'][0]


def paced_fill(
  shared: Shared, client_id: str
) -> Callable[[], Awaitable[Decimal | None]]:
  """The `read` that `wait_final` polls an order with. It only asks the venue when a read
  is due, ever less often down to once in `SLOWEST`, and the rate limit allows it."""
  pause = PAUSE
  due = monotonic()

  async def read() -> Decimal | None:
    """What the order filled, unsigned; `None` when it is not over or no read is due."""
    nonlocal pause, due
    if monotonic() >= due and shared.limit.left() <= 0:
      due = monotonic() + pause
      pause = min(pause * 2, SLOWEST)
      row = await read_order(shared, client_id)
      if is_over(row):
        return filled(row)

  return read


async def place_limit(
  shared: Shared, request: LimitOrder, *, client_id: str, confirm: timedelta | None
) -> OrderResponse:
  """Place an order that may wait, and give it up to `confirm` to be over.

  Raises:
    Error: See `send`.
  """
  placed = response(await send(shared, request, client_id))
  if placed.filled_qty is not None:
    return placed
  return await wait_final(placed, paced_fill(shared, client_id), confirm)


async def attempt(
  shared: Shared, request: Callable[[], Awaitable[T]], *, times: int
) -> T:
  """Send `request` until it succeeds, up to `times`, as the rate limit allows.

  Raises:
    Error: The last failure, or a longer pause than `LONGEST_WAIT`.
  """
  for n in range(times - 1):
    await shared.limit.opened()
    try:
      return await request()
    except Error:
      await asyncio.sleep(PAUSE * 2**n)
  await shared.limit.opened()
  return await request()


async def withdraw(shared: Shared, client_id: str) -> OrderRow:
  """Cancel an order and read it until it is over. It may have filled first.

  Raises:
    Error: No cancel was answered, or the order was not over in time: it may still rest
      or fill.
  """

  async def cancel() -> OrderRow | None:
    """Cancel it; `None` when it is executing or over, and has to be read."""
    try:
      return await shared.client.orders.cancel({'client_order_id': client_id})
    except ClientBadRequest as exc:
      if exc.code not in (*OVER, 'order_queued'):
        raise

  async def read_final() -> OrderRow:
    """The order, once it is over."""
    row = await read_order(shared, client_id)
    if not is_over(row):
      raise ApiError('The order is not over')
    return row

  row = await attempt(shared, lambda: shared.request(cancel), times=CANCEL_TRIES)
  if row is not None and is_over(row):
    return row
  await asyncio.sleep(PAUSE)
  return await attempt(shared, read_final, times=FINAL_READS)


async def execute(shared: Shared, request: LimitOrder, client_id: str) -> OrderRow:
  """Place an order, give it `FILL_READS` to fill, cancel it if it has not, and return it
  once it is over. Nothing rests afterwards, unless this raises `ApiError`.

  Cancelling its task, as a loop that shuts down does, only brings the order's cancel
  forward.

  Raises:
    AuthError, OrderRejected, BadRequest, RateLimited: Nothing was placed; see `send`.
    ApiError: The order may still rest or fill. The message has its ids.
  """
  name = f'Variational order with client id {client_id}'
  try:
    row = await send(shared, request, client_id)
  except REFUSED:
    raise
  except (Exception, asyncio.CancelledError):
    pass  # It may have been placed.
  else:
    if is_over(row):
      return row
    name = f'Variational order {row["order_id"]} (client id {client_id})'
    try:
      for _ in range(FILL_READS):
        await asyncio.sleep(PAUSE)
        row = await read_order(shared, client_id)
        if is_over(row):
          return row
    except (Exception, asyncio.CancelledError):
      pass  # Its state is unknown.
  while True:
    try:
      return await withdraw(shared, client_id)
    except asyncio.CancelledError:
      pass  # The order still comes first, and a cancel can be repeated.
    except Exception as exc:
      raise ApiError(f'{name} may still rest or fill', *exc.args) from exc


async def place_market(
  shared: Shared, request: LimitOrder, *, client_id: str
) -> OrderResponse:
  """Fill an order now, at its price or better, or cancel it (ADR 0090).

  The work has its own task: however often the caller is cancelled, the order is followed
  to its end, and that end logged, before the cancellation goes on.

  Raises:
    Error: See `execute` and `response`.
  """
  work = asyncio.create_task(execute(shared, request, client_id))
  try:
    return response(await asyncio.shield(work))
  except asyncio.CancelledError:
    while not work.done():
      try:
        await asyncio.wait([work])
      except asyncio.CancelledError:
        pass  # Cancelled again: the order still comes first.
    if work.cancelled():
      log.warning('Variational order with client id %s was not sent', client_id)
    elif (failure := work.exception()) is not None:
      log.error('Caller cancelled: %s', failure)
    else:
      row = work.result()
      log.warning(
        'Caller cancelled: Variational order %s (client id %s) ended %s, filled %s',
        row['order_id'],
        client_id,
        row['status'],
        filled(row),
      )
    raise


async def cancel_order(shared: Shared, id: str) -> OrderRow:
  """Cancel one order.

  Raises:
    OrderNotFound: It filled, was rejected or is unknown.
    BadRequest: It is being executed: it may still fill.
  """

  async def cancel() -> OrderRow:
    """Cancel it, telling an order that is over apart."""
    try:
      return await shared.client.orders.cancel({'order_id': id})
    except ClientBadRequest as exc:
      if exc.code in (*OVER, 'order_not_found'):
        raise OrderNotFound(*exc.args) from exc
      raise

  return await shared.call(cancel)


async def cancel_open_orders(shared: Shared, symbol: str) -> CanceledOrders:
  """Cancel every order of the account waiting in the market, in one request."""
  return await shared.call(
    lambda: shared.client.orders.cancel_batch({'symbol': symbol})
  )


def filled(row: OrderRow) -> Decimal:
  """What an order filled, unsigned: all of it or nothing."""
  size = row['size']
  return size if row['status'] == 'filled' and size is not None else Decimal(0)


def order_state(row: OrderRow) -> OrderState:
  """An order's state. Its price is its limit, else what it filled or triggers at, else
  zero. The size is zero for a stop that takes the position's when it triggers."""
  price = row.get('price') or row.get('fill_price') or row.get('trigger_price')
  return OrderState(
    id=row['order_id'],
    price=price or Decimal(0),
    qty=signed(row['size'] or Decimal(0), row['side']),
    filled_qty=signed(filled(row), row['side']),
    active=not is_over(row),
    details=row,
  )


async def query_order(shared: Shared, id: str, *, symbol: str) -> OrderState | None:
  """Look an order up by id, whatever its status; `None` when the account has none, or it
  belongs to another market."""

  async def fetch() -> OrderRow | None:
    """The order, `None` for an unknown id."""
    try:
      return await shared.client.orders.get(id)
    except ClientBadRequest as exc:
      if exc.code != 'order_not_found':
        raise

  row = await shared.call(fetch)
  if row is not None and row['symbol'] == symbol:
    return order_state(row)


async def open_orders(shared: Shared, symbol: str) -> Sequence[OrderState]:
  """The account's limit orders waiting or executing in the market. Take-profit, stop-loss
  and stop-limit orders are left out."""
  page = await shared.call(lambda: shared.client.orders.list(symbol=symbol))
  return [order_state(row) for row in page['results'] if row['type'] == 'limit']
