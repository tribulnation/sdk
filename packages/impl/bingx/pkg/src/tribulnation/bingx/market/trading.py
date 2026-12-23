"""Order placement, cancellation and lookup: what spot and perpetuals share. Order ids are
BingX's integers, as strings."""

from collections import deque
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
import asyncio
import logging

from typing_extensions import (
  Awaitable,
  Callable,
  Collection,
  Literal,
  Mapping,
  NamedTuple,
  Sequence,
  TypeVar,
)
from typed_bingx import BadRequest as ClientBadRequest
from typed_bingx.spot.trade import Trade as SpotTrade
from typed_bingx.spot.trade.order_detail import SpotOrderDetail
from typed_bingx.spot.trade.schemas import SpotOrder
from typed_bingx.swap.trade import Trade as SwapTrade
from typed_bingx.swap.trade.schemas import Order as SwapOrder
from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  OrderNotFound,
  OrderRejected,
  PositionLimitExceeded,
)
from tribulnation.sdk.market import (
  CancelAfter,
  Order,
  OrderResponse,
  OrderState,
  Rules,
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
REPEATED_CLIENT_ID = 101400
"""A refusal that BingX also uses for a client order id that was already used: the
caller's, or a generated one when a retry sends the same request again."""
POSITION_LIMITS = (101209, 101429, 110287, 112414)
"""Refusals of an order that would take a perpetual position past a limit."""
PLACES_PER_SECOND = 10
READS_PER_SECOND = 10
"""How many placements and lookups to send in a second. BingX allows that many, and more
lookups on perpetuals. One too many blocks that call for about 5 minutes."""
MISSING_PAUSE = 10
"""Seconds until an order that was not found is read again. A cancelled order can be
missing for more than 6 seconds, and BingX blocks a call that keeps failing."""
MIN_TIMER = timedelta(seconds=10)
MAX_TIMER = timedelta(seconds=120)


async def outcome(work: Awaitable[R]) -> R | Exception:
  """The result of `work`, or its error."""
  try:
    return await work
  except Exception as exc:
    return exc


async def in_groups(
  items: Sequence[T], send: Callable[[T], Awaitable[R]], *, size: int
) -> list[R | Exception]:
  """`send` every item, `size` at once and a second after the group before: one result per
  item, or its error."""
  results = list[R | Exception]()
  for first in range(0, len(items), size):
    if first:
      await asyncio.sleep(1)
    group = items[first : first + size]
    results += await asyncio.gather(*[outcome(send(item)) for item in group])
  return results


class Terms(NamedTuple):
  """What an order asks for, and what tells it from another under its client order id."""

  qty: Decimal
  """Signed, negative for a sell."""
  price: Decimal
  reduce_only: bool = False
  post_only: bool = False


@dataclass(frozen=True, kw_only=True)
class Placement:
  """An order ready to send."""

  terms: Terms
  own_id: bool
  """Whether the caller gave its client order id, which may then be used already."""
  send: Callable[[], Awaitable[OrderResponse]]
  """Send it, once."""


def limit_terms(symbol: str, order: Order, rules: Rules) -> Terms:
  """The size and price of an SDK order as a BingX limit order.

  Not BingX's own market order, which takes no price. BingX cuts a price or size that is
  off its step instead of refusing it, so both are checked here. A `MARKET` price is
  rounded to the step on the stricter side.

  Raises:
    ValueError: The price or the size is not positive or is off its step.
  """
  qty, price = to_decimal(order['qty']), to_decimal(order['price'])
  if order['type'] == 'MARKET':
    price = rules.trunc_price(price) if qty > 0 else rules.ceil_price(price)
  if not qty or qty % rules.step_size:
    raise ValueError(f'{symbol} sizes are multiples of {rules.step_size}, got {qty}')
  if price <= 0 or not rules.valid_price(price):
    raise ValueError(f'{symbol} prices are multiples of {rules.tick_size}, got {price}')
  return Terms(qty, price)


async def sent(request: Awaitable[R], *, unclear: Collection[int], again: bool) -> R:
  """The reply to a placement, telling a refusal apart.

  Raises:
    OrderRejected: BingX refused the order with a code of its own, and nothing rests.
    BadRequest: There is no code, or it is one of `unclear`, which can stand for a client
      order id already used, whose first order may be open. Or the order is sent `again` by
      an SDK retry: a refusal says nothing about the first try.
  """
  try:
    return await request
  except ClientBadRequest as exc:
    if again or exc.code is None or exc.code in unclear:
      raise
    elif exc.code in POSITION_LIMITS:
      raise PositionLimitExceeded(*exc.args) from exc
    else:
      raise OrderRejected(*exc.args) from exc


@dataclass
class Lookups:
  """The order reads of one placement call, kept within what BingX allows."""

  query: Callable[[str], Awaitable[OrderState | None]]
  """Look an order up by id."""
  found: dict[str, OrderState] = field(default_factory=dict[str, OrderState])
  """Each order as last read."""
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
      state = await self.query(id)
      if state is not None:
        self.resume[id] = now + pause
        self.found[id] = state
      return state


def checked(state: OrderState, terms: Terms) -> OrderResponse:
  """The answer for an order placed with a client order id of the caller's, from what
  BingX has under its id.

  Raises:
    BadRequest: It is another order than the one asked for.
  """
  row = state.details
  found = Terms(
    state.qty,
    state.price,
    reduce_only=row.get('reduceOnly', False),
    post_only=row.get('postOnly', False),
  )
  if found != terms:
    raise BadRequest('The client order id already belongs to another order', row)
  return OrderResponse(
    id=state.id,
    filled_qty=None if state.active else abs(state.filled_qty),
    details=row,
  )


class Placed(NamedTuple):
  """An order that was sent."""

  response: OrderResponse
  terms: Terms | None
  """What to compare the order with: set when its client order id is the caller's."""


async def place_order(lookups: Lookups, placement: Placement) -> Placed:
  """Send one order, once. `filled_qty` is set when BingX says the order is done.

  BingX can answer a client order id already used with its first order, as if it were the
  new one, and place nothing. So with an id from the caller, the fill and the details come
  from a read of the order, never from the reply; if that read fails, both are `None`.

  Raises:
    OrderRejected: BingX refused the order: nothing rests.
    BadRequest: The client order id was used before, or may have been, and the earlier
      order may rest; or the request is invalid and was not sent.
    ApiError: The outcome is unknown: the order may rest.
  """
  response = await placement.send()
  if not placement.own_id:
    return Placed(response, None)
  try:
    state = await lookups.read(response.id)
  except Exception:
    log.warning('Order %s: reading it back failed', response.id, exc_info=True)
    state = None
  if state is None:
    return Placed(OrderResponse(id=response.id), placement.terms)
  else:
    return Placed(checked(state, placement.terms), placement.terms)


async def confirmed(
  placed: Placed,
  lookups: Lookups,
  timeout: timedelta | None,
  *,
  pause: float = 0,
) -> OrderResponse:
  """The answer with the order's fill, waiting up to `timeout` for it to be done unless it
  is known already. A read that `lookups` holds back counts as not done.

  Raises:
    BadRequest: The client order id already belongs to another order.
  """

  async def read() -> Decimal | None:
    """The order's unsigned fill once it is done."""
    state = await lookups.read(response.id, pause=pause)
    if state is not None and not state.active:
      return abs(state.filled_qty)

  response, terms = placed
  if response.filled_qty is not None:
    return response
  final = await wait_final(response, read, timeout)
  # `wait_final` swallows what a read raises, so the comparison comes after it.
  state = lookups.found.get(response.id)
  if state is not None and terms is not None:
    return checked(state, terms)
  else:
    return final


def raise_first(results: Sequence[object]):
  """Raise the first error of a batch of cancels, an `OrderNotFound` only when there is no
  other: after another error, an order may still rest."""
  errors = [result for result in results if isinstance(result, Exception)]
  if errors:
    raise min(errors, key=lambda error: isinstance(error, OrderNotFound))


async def cancel_all_after(
  shared: Shared, trade: SpotTrade | SwapTrade, after: timedelta
) -> CancelAfter:
  """Set the account's timer for the orders of `trade`, in whole seconds; `timedelta(0)`
  disarms it.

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

  async def send() -> str | None:
    """The timer's new status. BingX wants a time to disarm too, and ignores it."""
    if seconds:
      reply = await trade.cancel_all_after('ACTIVATE', time_out=seconds)
    else:
      reply = await trade.cancel_all_after('CLOSE', time_out=10)
    return reply.get('status')

  status = await shared.call(send)
  if status != ('ACTIVATED' if seconds else 'CLOSED'):
    raise ApiError('BingX did not confirm the cancel-all timer', status)
  return timer


def order_state(
  row: SpotOrder | SpotOrderDetail | SwapOrder, *, active: bool
) -> OrderState:
  """An order's amounts, signed by its side. Some trailing orders have an empty price."""
  return OrderState(
    id=str(row['orderId']),
    price=row['price'] or Decimal(0),
    qty=signed(row['origQty'], row['side']),
    filled_qty=signed(row['executedQty'], row['side']),
    active=active,
    details=row,
  )
