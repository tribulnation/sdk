"""Order placement, cancellation and lookup. Order ids are BingX's integers, as strings."""

from collections import deque
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4
import asyncio
import logging
import re

from typing_extensions import Awaitable, Callable, Literal, Mapping, Sequence, TypeVar
from typed_bingx import BadRequest as ClientBadRequest
from typed_bingx.spot.trade.cancel_all_after import CancelAllAfterResponse
from typed_bingx.spot.trade.cancel_all_orders import CancelAllOrdersResponse
from typed_bingx.spot.trade.order_detail import SpotOrderDetail
from typed_bingx.spot.trade.place_order import LimitOrder
from typed_bingx.spot.trade.schemas import (
  SpotCancelledOrder,
  SpotOrder,
  SpotPlacedOrder,
)
from tribulnation.sdk.core import ApiError, BadRequest, OrderNotFound, OrderRejected
from tribulnation.sdk.market import (
  CancelAfter,
  Order,
  OrderResponse,
  OrderState,
  Rules,
  Settings,
)
from tribulnation.sdk.util import to_decimal, wait_final

from ..core import Shared
from .common import signed

log = logging.getLogger(__name__)

T = TypeVar('T')
R = TypeVar('R')

TIME_IN_FORCE: Mapping[
  Literal['LIMIT', 'POST_ONLY', 'MARKET'], Literal['GTC', 'PostOnly', 'IOC']
] = {'LIMIT': 'GTC', 'POST_ONLY': 'PostOnly', 'MARKET': 'IOC'}
"""BingX's time in force for each SDK order type."""
FINAL = ('FILLED', 'CANCELED', 'EXPIRED', 'FAILED')
"""The statuses of an order that is done. One BingX does not document counts as open."""
REPEATED_CLIENT_ID = 101400
"""A refusal that BingX also uses for a client order id that was already used."""
CATCH_ALL = (100400, 100421)
"""Refusals for many reasons. BingX documents no code for a repeated client order id on
spot, so it may be one of these."""
NOT_FOUND = 100404
"""The code of a lookup of an order BingX does not find."""
GONE = re.compile(
  r'filled or cancell?ed already|not exist or cancell?ed or filled', re.IGNORECASE
)
"""How BingX words, with a `CATCH_ALL` code, that the order to cancel is not open."""
PLACES_PER_SECOND = 10
CANCELS_PER_SECOND = 5
READS_PER_SECOND = 10
"""How many placements, cancels and lookups BingX allows in a second. One too many blocks
that call for about 5 minutes."""
MISSING_PAUSE = 10
"""Seconds until an order that was not found is read again. A cancelled order can be
missing for more than 6 seconds, and BingX blocks a call that keeps failing."""
MIN_TIMER = timedelta(seconds=10)
MAX_TIMER = timedelta(seconds=120)


async def in_groups(
  items: Sequence[T], send: Callable[[T], Awaitable[R]], *, size: int
) -> list[R | Exception]:
  """`send` every item, `size` at once and a second after the group before: one result per
  item, or its error."""

  async def one(item: T) -> R | Exception:
    """The result of one item, or its error."""
    try:
      return await send(item)
    except Exception as exc:
      return exc

  results = list[R | Exception]()
  for first in range(0, len(items), size):
    if first:
      await asyncio.sleep(1)
    group = items[first : first + size]
    results += await asyncio.gather(*[one(item) for item in group])
  return results


def order_request(
  symbol: str, order: Order, rules: Rules, *, settings: Settings = {}
) -> LimitOrder:
  """BingX's request for an SDK order, always a limit order.

  Not BingX's own market order, which takes no price. BingX cuts a price or size that is
  off its step instead of refusing it, so both are checked here. A `MARKET` price is
  rounded to the step on the stricter side. An order without a client order id gets a new
  one.

  Raises:
    ValueError: A `bingx` setting is given, or the price or the size is not positive or
      is off its step.
  """
  if settings.get('bingx'):
    raise ValueError(f'BingX spot orders take no settings, got {settings}')
  qty, price = to_decimal(order['qty']), to_decimal(order['price'])
  if order['type'] == 'MARKET':
    price = rules.trunc_price(price) if qty > 0 else rules.ceil_price(price)
  if not qty or qty % rules.step_size:
    raise ValueError(f'{symbol} sizes are multiples of {rules.step_size}, got {qty}')
  if price <= 0 or not rules.valid_price(price):
    raise ValueError(f'{symbol} prices are multiples of {rules.tick_size}, got {price}')
  client_id = order.get('client_order_id')
  return LimitOrder(
    symbol=symbol,
    type='LIMIT',
    side='BUY' if qty > 0 else 'SELL',
    price=price,
    quantity=abs(qty),
    timeInForce=TIME_IN_FORCE[order['type']],
    newClientOrderId=uuid4().hex if client_id is None else client_id,
  )


def refused(exc: ClientBadRequest, *, own_id: bool) -> bool:
  """Whether a failed placement proves that no order rests: BingX refused it with a code
  of its own that cannot stand for a client order id already used, whose first order may
  be open. Only an id the caller gave (`own_id`) can be used already."""
  if exc.code is None or exc.code == REPEATED_CLIENT_ID:
    return False
  else:
    return not own_id or exc.code not in CATCH_ALL


@dataclass
class Lookups:
  """The order reads of one placement call, kept within what BingX allows."""

  shared: Shared
  symbol: str
  sent: deque[float] = field(
    default_factory=lambda: deque[float](maxlen=READS_PER_SECOND)
  )
  """When the last reads went out."""
  resume: dict[str, float] = field(default_factory=dict[str, float])
  """When each order may be read again."""

  async def read(self, id: str, *, pause: float = 0) -> OrderState | None:
    """The order, or `None` when BingX does not find it or it is too soon to ask: after
    `READS_PER_SECOND` reads within a second, `pause` seconds after the order's last read,
    or `MISSING_PAUSE` after one that failed or found nothing."""
    now = asyncio.get_running_loop().time()
    free = len(self.sent) < READS_PER_SECOND or now - self.sent[0] >= 1
    if free and now >= self.resume.get(id, now):
      self.sent.append(now)
      self.resume[id] = now + MISSING_PAUSE
      state = await query_order(self.shared, self.symbol, id)
      if state is not None:
        self.resume[id] = now + pause
      return state


async def place_order(
  lookups: Lookups, order: Order, rules: Rules, *, settings: Settings = {}
) -> OrderResponse:
  """Send one order, once. `filled_qty` is set when BingX says the order is done.

  BingX can answer a client order id already used with its first order, as if it were the
  new one, and place nothing. So with an id from the caller, the fill comes from a read of
  the order, never from the reply; if that read fails, `filled_qty` is `None`.

  Raises:
    OrderRejected: BingX refused the order: nothing rests.
    BadRequest: The client order id was used before, or may have been, and the earlier
      order may rest; or the request is invalid and was not sent.
    ApiError: The outcome is unknown: the order may rest.
    ValueError: See `order_request`.
  """
  shared = lookups.shared
  request = order_request(lookups.symbol, order, rules, settings=settings)
  own_id = order.get('client_order_id') is not None

  async def send() -> SpotPlacedOrder:
    """Send it, telling a refusal apart."""
    try:
      return await shared.client.spot.trade.place_order(request)
    except ClientBadRequest as exc:
      if refused(exc, own_id=own_id):
        raise OrderRejected(*exc.args) from exc
      raise

  placed = await shared.call(send)
  id = str(placed['orderId'])
  if own_id:
    return await read_back(lookups, OrderResponse(id=id, details=placed), request)
  else:
    return OrderResponse(
      id=id,
      filled_qty=placed['executedQty'] if placed['status'] in FINAL else None,
      details=placed,
    )


async def read_back(
  lookups: Lookups, response: OrderResponse, request: LimitOrder
) -> OrderResponse:
  """`response` with the fill and details of the order BingX has under its id, unchanged
  if that cannot be read.

  Raises:
    BadRequest: It is another order than the one requested.
  """
  try:
    state = await lookups.read(response.id)
  except Exception:
    log.warning('Order %s: reading it back failed', response.id, exc_info=True)
    state = None
  if state is None:
    return response
  row = state.details
  asked = (request['side'], request['price'], request.get('quantity'))
  if (row['side'], row['price'], row['origQty']) != asked:
    raise BadRequest('The client order id already belongs to another order', row)
  return OrderResponse(
    id=response.id,
    filled_qty=None if state.active else abs(state.filled_qty),
    details=row,
  )


async def confirmed(
  response: OrderResponse,
  lookups: Lookups,
  timeout: timedelta | None,
  *,
  pause: float = 0,
) -> OrderResponse:
  """`response` with the order's fill, waiting up to `timeout` for it to be done unless it
  is known already. A read that `lookups` holds back counts as not done."""

  async def read() -> Decimal | None:
    """The order's unsigned fill once it is done."""
    state = await lookups.read(response.id, pause=pause)
    if state is not None and not state.active:
      return abs(state.filled_qty)

  if response.filled_qty is None:
    return await wait_final(response, read, timeout)
  else:
    return response


async def cancel_order(shared: Shared, symbol: str, id: str) -> SpotCancelledOrder:
  """Cancel one order.

  Raises:
    OrderNotFound: The order is not open (filled, cancelled or unknown).
    BadRequest: BingX refused the cancel for another reason.
  """

  async def send() -> SpotCancelledOrder:
    """Send it, telling an order that is not open apart."""
    try:
      return await shared.client.spot.trade.cancel_order(
        symbol=symbol, order_id=int(id)
      )
    except ClientBadRequest as exc:
      if exc.code in CATCH_ALL and GONE.search(str(exc)):
        raise OrderNotFound(*exc.args) from exc
      raise

  return await shared.call(send)


async def cancel_open_orders(shared: Shared, symbol: str) -> CancelAllOrdersResponse:
  """Cancel every open order of the pair, in one request. Without a symbol BingX would
  cancel those of the whole account."""
  return await shared.call(lambda: shared.client.spot.trade.cancel_all_orders(symbol))


async def cancel_all_after(shared: Shared, after: timedelta) -> CancelAfter:
  """Set the account's timer, in whole seconds; `timedelta(0)` disarms it.

  Raises:
    BadRequest: `after` is not a whole number of seconds, or outside 10 to 120 s.
    ApiError: BingX did not confirm it.
  """
  timer = CancelAfter.checked(
    after, scope='account', min_after=MIN_TIMER, max_after=MAX_TIMER
  )
  seconds, fraction = divmod(after, timedelta(seconds=1))
  if fraction:
    raise BadRequest(f'BingX timers are whole seconds, not {after}')

  async def send() -> CancelAllAfterResponse:
    """Send it. BingX wants a time to disarm too, and ignores it."""
    if seconds:
      return await shared.client.spot.trade.cancel_all_after(
        'ACTIVATE', time_out=seconds
      )
    else:
      return await shared.client.spot.trade.cancel_all_after('CLOSE', time_out=10)

  reply = await shared.call(send)
  if reply.get('status') != ('ACTIVATED' if seconds else 'CLOSED'):
    raise ApiError('BingX did not confirm the cancel-all timer', reply)
  return timer


def order_state(row: SpotOrder | SpotOrderDetail) -> OrderState:
  """An order's amounts, signed by its side."""
  return OrderState(
    id=str(row['orderId']),
    price=row['price'],
    qty=signed(row['origQty'], row['side']),
    filled_qty=signed(row['executedQty'], row['side']),
    active=row['status'] not in FINAL,
    details=row,
  )


async def query_order(shared: Shared, symbol: str, id: str) -> OrderState | None:
  """Look an order up by id, open or done; `None` when BingX does not find it."""

  async def fetch() -> SpotOrderDetail | None:
    """The order, or `None` for one that is not found."""
    try:
      return await shared.client.spot.trade.order_detail(
        symbol=symbol, order_id=int(id)
      )
    except ClientBadRequest as exc:
      if exc.code != NOT_FOUND:
        raise

  row = await shared.call(fetch)
  if row is not None:
    return order_state(row)


async def open_orders(shared: Shared, symbol: str) -> Sequence[OrderState]:
  """The account's resting limit orders of the pair; stop and trigger orders are left
  out."""
  found = await shared.call(lambda: shared.client.spot.trade.open_orders(symbol))
  return [order_state(row) for row in found['orders'] if row['type'] == 'LIMIT']
