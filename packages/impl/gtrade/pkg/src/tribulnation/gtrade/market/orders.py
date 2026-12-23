"""Placing and cancelling orders.

An order is prepared by the venue, signed here and sent through the node; the venue then
fills it at the oracle's price some seconds later.
"""

from decimal import Decimal
import asyncio
import logging

from typing_extensions import Sequence
from typed_gtrade.trading.schemas import Order as VenueOrder, Position, PreparedOrder
from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  Error,
  NetworkError,
  OpenInterestCapped,
  OrderNotFound,
  OrderRejected,
)
from tribulnation.sdk.market import Order, OrderResponse
from tribulnation.sdk.util import to_decimal

from ..core import Shared, error_code
from ..sender import Placement, Sent
from .common import Settings
from .lookup import (
  POLL,
  get_order,
  is_final,
  market_orders,
  pending_elsewhere,
  refresh,
  settled_positions,
)
from .prepare import (
  closable,
  on_grid,
  opening,
  prepare_close,
  prepare_open,
  random_client_order_id,
  withdraw,
)

log = logging.getLogger(__name__)

CANCEL_WAIT = 10.0
"""Seconds a cancel may take to show."""
ID_WAIT = 2.0
"""Seconds to wait for an order's final id once it is sent."""


async def send(
  shared: Shared, prepared: PreparedOrder, *, placement: Placement | None = None
) -> Sent:
  """Sign and send a prepared order. The orders of unknown outcome are looked up first:
  one the venue has on the chain ran, and the next transaction counts on from it."""
  for held in shared.sender.unknown()[:1]:
    await refresh(shared, held)
  return await shared.sender.send(prepared, placement=placement)


async def route(
  shared: Shared, symbol: str, *, qty: Decimal, price: Decimal, client_id: str
) -> tuple[Placement, Position | None]:
  """Decide what an order does now, with the position it closes, if any.

  Raises:
    ApiError: An earlier order is unresolved: this one could open a hedge, or close a
      position twice.
  """
  # Read before the positions: an order that fills in between shows in one of them.
  elsewhere = await pending_elsewhere(shared, symbol)
  positions = await settled_positions(shared, symbol)
  position = closable(shared, symbol, positions, elsewhere, qty=qty)
  if position is None:
    growing, leverage = False, shared.leverages.get(symbol)
  else:
    growing = bool(opening(shared, symbol, elsewhere, side=position['side']))
    leverage = None
  placement = Placement(
    symbol=symbol,
    qty=qty,
    price=price,
    client_id=client_id,
    closes=None if position is None else position['id'],
    sizes={row['id']: row['size'] for row in positions},
    growing=growing,
    leverage=leverage,
  )
  return placement, position


async def place_order(
  shared: Shared, symbol: str, order: Order, *, settings: Settings
) -> OrderResponse:
  """Prepare a market order, sign it and send it: a close of the largest opposite trade
  if there is one, else an open.

  A `client_order_id` used before is a retry: the bytes signed for it are sent again, and
  nothing new is signed. An order without one gets a random one, which the errors name.

  Raises:
    ValueError: The order or its settings are malformed, or its client order id is
      another order's.
    NotImplementedError: The order is not a `MARKET` one.
    LeverageNotSet: The order opens, and no leverage was set.
    OrderRejected: The venue or the node refused the order; nothing was sent.
    ApiError: Nothing was sent: an earlier order is unresolved, and this one could open a
      hedge, or the venue did not prepare it and gave no code of its own for why.
    NetworkError: Whether the order was placed is unknown; it may still fill.
  """
  if order['type'] != 'MARKET':
    raise NotImplementedError(
      'gTrade takes MARKET orders only: a limit can fill worse than its price, and '
      'cannot close a position'
    )
  if unknown := set(settings) - Settings.__optional_keys__:
    raise ValueError(f'gTrade has no order settings {sorted(unknown)}')
  reduce_only = settings.get('reduce_only', False)
  shared.require_agent()
  qty, price = to_decimal(order['qty']), to_decimal(order['price'])
  if qty == 0 or price <= 0:
    raise ValueError(f'gTrade orders need a size and a positive price: {order}')
  on_grid(price, (await shared.market(symbol))['pricePrecision'], 'prices')
  named = order.get('client_order_id')
  client_id = named or random_client_order_id()
  sender = shared.sender
  async with sender.routes[symbol]:
    # A send outlives a cancelled caller, who no longer holds the route: once it is
    # answered, the order is in `sent`.
    async with sender.lock:
      pass
    sent = sender.find_client_id(client_id)
    if sent is not None:
      await retry(
        shared, sent, symbol=symbol, qty=qty, price=price, reduce_only=reduce_only
      )
    else:
      placement, position = await route(
        shared, symbol, qty=qty, price=price, client_id=client_id
      )
      if position is not None:
        prepared = await prepare_close(shared, placement, position)
      elif reduce_only:
        raise OrderRejected(f'gTrade {symbol}: there is no position to close')
      else:
        prepared = await prepare_open(shared, placement, named=bool(named))
      try:
        sent = await send(shared, prepared, placement=placement)
      except OrderRejected:
        await withdraw(shared, prepared['order'])
        raise
    await wait_landed(shared, sent)
  sent.ids.add(sent.order['id'])
  return response_of(sent)


async def retry(
  shared: Shared,
  sent: Sent,
  *,
  symbol: str,
  qty: Decimal,
  price: Decimal,
  reduce_only: bool,
):
  """Send an order's own bytes again, unless they landed. An order that never left this
  machine is routed again first: it must still do what it was signed for.

  Raises:
    ValueError: The client order id is another order's, or the order opens a position
      and the retry may only close one.
    OrderRejected: The order can never execute.
    ApiError: The order was never sent, and an earlier one is unresolved.
    NetworkError: The outcome is still unknown.
  """
  placement = sent.placement
  if placement is None or (placement.symbol, placement.qty, placement.price) != (
    symbol,
    qty,
    price,
  ):
    raise ValueError(f'The client_order_id is already that of gTrade {sent}')
  if reduce_only and placement.closes is None:
    raise ValueError(f'gTrade {sent} opens a position: it was sent without reduce_only')
  await refresh(shared, sent)
  if shared.sender.is_dead(sent):
    raise OrderRejected(f'gTrade {sent} was not placed: use a new client_order_id')
  if not sent.tried:
    now, _ = await route(
      shared, symbol, qty=qty, price=price, client_id=placement.client_id
    )
    if now != placement:
      sent.refused = True
      raise OrderRejected(
        f'gTrade {sent} was never sent, and the positions or the leverage changed since: '
        'use a new client_order_id'
      )
  await shared.sender.resend(sent)


async def wait_landed(shared: Shared, sent: Sent):
  """Report a sent order, and wait a moment for its final id. The order is on its way: no
  failure of a read is raised.

  Raises:
    OrderRejected: The transaction was mined without creating an order.
  """
  loop = asyncio.get_running_loop()
  deadline = loop.time() + ID_WAIT
  while not sent.landed:
    try:
      await refresh(shared, sent)
    except Error:
      log.warning('gTrade %s was sent, but not read', sent, exc_info=True)
    if loop.time() >= deadline:
      break
    elif not sent.landed:
      await asyncio.sleep(POLL)
  if sent.refused:
    raise OrderRejected(f'gTrade {sent} was mined, but created no order')


def response_of(sent: Sent) -> OrderResponse:
  """The placement's answer.

  Raises:
    OpenInterestCapped: The order was rejected at the market's open-interest cap.
    OrderRejected: The order was rejected or cancelled, filling nothing.
  """
  order = sent.order
  if order['status'] in ('rejected', 'canceled'):
    kind = OpenInterestCapped if order['reason'] == 'EXPOSURE_LIMITS' else OrderRejected
    raise kind(f'gTrade {order["status"]} order {order["id"]}: {order["reason"]}')
  fill = order['fill']
  return OrderResponse(
    id=order['id'],
    details={'order': order, 'transaction': sent.transaction.hash},
    filled_qty=None if fill is None else fill['size'],
  )


async def cancel_order(shared: Shared, id: str) -> VenueOrder:
  """Cancel an order by id, or by transaction hash when this client sent it, and wait
  until it is: the cancel is a transaction too. A market order that timed out gets its
  collateral back this way.

  Raises:
    OrderNotFound: The order is unknown or done.
    BadRequest: The order is pending, and too young to reclaim.
    ApiError: The order may have been sent, and nothing on the chain can be cancelled yet;
      the node refused the cancel; or the id names two orders sent here.
    NetworkError: The cancel may have been sent, or does not show in time.
  """
  shared.require_agent()
  sent = shared.sender.find(id)
  if sent is not None:
    await refresh(shared, sent)
    if not sent.tried or shared.sender.is_dead(sent) or is_final(sent.order):
      raise OrderNotFound(f'gTrade {sent} was not sent, or is done')
    elif not sent.landed:
      raise ApiError(f'gTrade {sent} may have been sent, and cannot be cancelled yet')
    id = sent.order['id']
  try:
    prepared = await shared.call(lambda: shared.client.trading.orders.cancel(id))
  except BadRequest as exc:
    if error_code(exc) == 'ORDER_NOT_FOUND':
      raise OrderNotFound(*exc.args) from exc
    elif error_code(exc) == 'ORDER_NOT_MODIFIABLE':
      order = await get_order(shared, id)
      if order is None or is_final(order):
        raise OrderNotFound(*exc.args) from exc
    raise
  if prepared['transaction'] is None:
    return prepared['order']
  try:
    sent = await send(shared, prepared)
  except OrderRejected as exc:
    raise ApiError('The cancel was not sent', *exc.args) from exc
  deadline = asyncio.get_running_loop().time() + CANCEL_WAIT
  while asyncio.get_running_loop().time() < deadline:
    order = await get_order(shared, id)
    if order is not None and is_final(order):
      if order['status'] in ('canceled', 'timed_out'):
        return order
      raise OrderNotFound(f'gTrade order {id} was {order["status"]} before the cancel')
    await asyncio.sleep(POLL)
  raise NetworkError(
    f'The cancel of gTrade order {id} was sent, but does not show yet '
    f'(transaction {sent.transaction.hash})'
  )


async def cancel_open_orders(shared: Shared, symbol: str) -> Sequence[VenueOrder]:
  """Cancel every resting order on a market. A market order is left alone: the venue
  cancels none that is pending, and does not list one that timed out.

  Raises:
    Error: A cancel failed, as in `cancel_order`, and every other one was tried. Of several
      errors, `OrderNotFound` is raised only when there is no other: that order is gone.
  """
  rows = await market_orders(shared, symbol)
  results = await asyncio.gather(
    *[cancel_order(shared, row['id']) for row in rows if row['status'] == 'open'],
    return_exceptions=True,
  )
  cancelled = [result for result in results if not isinstance(result, BaseException)]
  failures = [result for result in results if isinstance(result, BaseException)]
  for failure in failures:
    log.warning('gTrade %s: a cancel failed', symbol, exc_info=failure)
  if failures:
    raise min(failures, key=lambda failure: isinstance(failure, OrderNotFound))
  return cancelled
