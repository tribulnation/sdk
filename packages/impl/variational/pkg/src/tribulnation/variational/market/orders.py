"""Order placement, cancellation and lookup. Order ids are Variational's UUIDs.

Placement only accepts an order; the venue executes it afterwards, whole or not at all.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from decimal import Decimal
from uuid import uuid4
import asyncio
import logging

from typing_extensions import Any, TypeVar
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
from tribulnation.sdk.util import to_decimal

from ..core import Shared
from .common import signed

log = logging.getLogger(__name__)
T = TypeVar('T')

FINAL = ('filled', 'rejected', 'canceled')
"""Statuses of an order that is over. Any other, new ones included, may still fill."""
OVER = ('order_filled', 'order_rejected')
"""Codes of a cancel that came too late."""
PAUSE = 1.0
"""Seconds before the second request of a kind about a `MARKET` order; then it doubles."""
FILL_READS = 2
"""Reads a `MARKET` order gets to fill, one per `PAUSE`, before it is cancelled."""
CANCEL_TRIES = 3
"""Cancels sent until one is answered."""
FINAL_READS = 4
"""Reads after the cancel until the order is over: it may be executing."""
WINDOW = 60.0
"""Seconds in which the venue gives back all the request weight an account spent."""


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
  request = LimitOrder(
    type='limit',
    symbol=symbol,
    side='buy' if qty > 0 else 'sell',
    size=abs(qty),
    price=to_decimal(order['price']),
    trigger_by='quote',
    max_slippage=None,
    reduce_only=reduce_only(settings),
  )
  client_id = order.get('client_order_id')
  if client_id is not None:
    request['client_order_id'] = client_id
  return request


async def send(shared: Shared, request: LimitOrder) -> OrderRow:
  """Place an order; the reply is the order as accepted.

  Raises:
    AuthError: The client has no API key, or it may not trade.
    OrderRejected: Variational refused the order: nothing rests.
    BadRequest: The client order id was already used, so the earlier order may rest; or
      the order is invalid and was not sent.
    RateLimited: Variational did not take the request.
    ApiError: The outcome is unknown: this order may rest or fill.
  """

  async def place() -> OrderRow:
    """Place it, telling the venue's refusals apart. One without a code is the client's
    own, for an invalid order it did not send."""
    try:
      return (await shared.client.orders.place(request))['placed'][0]
    except ClientBadRequest as exc:
      if exc.code in (None, 'duplicate_client_order_id'):
        raise
      raise OrderRejected(*exc.args) from exc

  return await shared.call(place)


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
    filled_qty=filled(row) if row['status'] in FINAL else None,
  )


async def back_off(failure: Error, *, pause: float = 0) -> None:
  """Wait `pause` seconds, or longer if the venue asked for it: it bans clients that go
  on over its limit. A 429 that names no time waits a whole `WINDOW`.

  Raises:
    Error: `failure`, when the venue asks for more than a `WINDOW`, as in a ban.
  """
  reply: Any = failure.args[1] if len(failure.args) > 1 else None
  asked = reply.get('retry_after_ms') if isinstance(reply, dict) else None
  if isinstance(asked, (int, float, Decimal)):
    pause = max(pause, float(asked) / 1000)
  elif isinstance(failure, RateLimited):
    pause = WINDOW
  if pause > WINDOW:
    raise failure
  await asyncio.sleep(pause)


async def attempt(
  request: Callable[[], Awaitable[T]], *, until: Callable[[T], bool], times: int
) -> T:
  """Send `request` up to `times`, until an answer passes `until`.

  Raises:
    Error: The last answer was a failure, or did not pass.
  """
  failure: Error = ApiError('no request was sent')
  for n in range(times):
    if n > 0:
      await back_off(failure, pause=PAUSE * 2 ** (n - 1))
    try:
      answer = await request()
    except Error as exc:
      failure = exc
    else:
      if until(answer):
        return answer
      failure = ApiError('the order is not over')
  raise failure


def is_over(row: OrderRow) -> bool:
  """Whether the order can no longer fill."""
  return row['status'] in FINAL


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
      if exc.code in (*OVER, 'order_queued'):
        return None
      raise

  async def read() -> OrderRow:
    """The order now."""
    page = await shared.call(
      lambda: shared.client.orders.list(client_order_id=client_id)
    )
    if not page['results']:
      raise ApiError('Variational does not list the order')
    return page['results'][0]

  row = await attempt(
    lambda: shared.call(cancel), until=lambda _: True, times=CANCEL_TRIES
  )
  if row is not None and is_over(row):
    return row
  await asyncio.sleep(PAUSE)
  return await attempt(read, until=is_over, times=FINAL_READS)


async def execute(shared: Shared, request: LimitOrder, client_id: str) -> OrderRow:
  """Place an order, give it `FILL_READS` to fill, cancel it if it has not, and return it
  once it is over. Nothing rests afterwards, unless this raises `ApiError`.

  Raises:
    AuthError, OrderRejected, BadRequest, RateLimited: Nothing was placed; see `send`.
    ApiError: The order may still rest or fill. The message has its ids.
  """
  name = f'Variational order with client id {client_id}'
  try:
    row = await send(shared, request)
  except (AuthError, OrderRejected, BadRequest, RateLimited):
    raise
  except Error as exc:
    row, failure = None, exc
  else:
    if is_over(row):
      return row
    name = f'Variational order {row["order_id"]} (client id {client_id})'
    failure = None
  try:
    if row is not None:
      id = row['order_id']
      await asyncio.sleep(PAUSE)
      try:
        return await attempt(
          lambda: shared.call(lambda: shared.client.orders.get(id)),
          until=is_over,
          times=FILL_READS,
        )
      except Error as exc:
        failure = exc  # It waits, or its state is unknown: either way it goes.
    if failure is not None:
      await back_off(failure)
    return await withdraw(shared, client_id)
  except Exception as exc:
    raise ApiError(f'{name} may still rest or fill', *exc.args) from exc


async def place_market(shared: Shared, request: LimitOrder) -> OrderResponse:
  """Fill an order now, at its price or better, or cancel it (ADR 0090).

  The work has its own task: when the caller is cancelled, the order is still followed
  to its end before the cancellation goes on.

  Raises:
    OrderRejected: Variational refused or rejected the order: nothing filled or rests.
    ApiError: The order may still rest or fill. The message has its ids.
  """
  client_id = request.setdefault('client_order_id', str(uuid4()))
  work = asyncio.create_task(execute(shared, request, client_id))
  try:
    return response(await asyncio.shield(work))
  except asyncio.CancelledError:
    await asyncio.wait([work])
    if work.cancelled() or (failure := work.exception()) is None:
      log.warning('Variational order with client id %s: caller cancelled', client_id)
    else:
      log.error('Caller cancelled, and: %s', failure)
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


async def query_order(shared: Shared, symbol: str, id: str) -> OrderState | None:
  """Look an order up by id, whatever its status; `None` when the account has none, or it
  belongs to another market."""

  async def fetch() -> OrderRow | None:
    """The order, `None` for an unknown id."""
    try:
      return await shared.client.orders.get(id)
    except ClientBadRequest as exc:
      if exc.code == 'order_not_found':
        return None
      raise

  row = await shared.call(fetch)
  return order_state(row) if row is not None and row['symbol'] == symbol else None


async def open_orders(shared: Shared, symbol: str) -> Sequence[OrderState]:
  """The account's limit orders waiting or executing in the market. Take-profit, stop-loss
  and stop-limit orders are left out."""
  page = await shared.call(lambda: shared.client.orders.list(symbol=symbol))
  return [order_state(row) for row in page['results'] if row['type'] == 'limit']
