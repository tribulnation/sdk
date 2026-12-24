"""Placing and cancelling orders.

An order is a call to gTrade's contract, built and signed here and sent through the node;
the oracle then fills it at its price about a second later.
"""

from dataclasses import replace
from decimal import Decimal
import asyncio
import logging

from typing_extensions import Sequence
from typed_gtrade import Canceled, Filled, PlacedOrder, SignedTransaction
from typed_gtrade.trading.schemas import TransactionRequest
from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  NetworkError,
  OpenInterestCapped,
  OrderNotFound,
  OrderRejected,
)
from tribulnation.sdk.market import Order, OrderResponse
from tribulnation.sdk.util import to_decimal

from ..core import Shared
from ..sent import Placement, Sent, reference_of
from .common import Settings
from .lookup import (
  NAMED,
  delays,
  land,
  open_orders,
  placed_elsewhere,
  read_state,
  refresh,
  settled_state,
)
from .prepare import build, closable, pair_of, random_client_order_id

log = logging.getLogger(__name__)

CANCEL_WAIT = 10.0
"""Seconds a cancel may take to be mined."""


async def place_order(
  shared: Shared, symbol: str, order: Order, *, settings: Settings
) -> OrderResponse:
  """Build a market order, sign it and send it: a close of the largest opposite trade if
  there is one, else an open.

  A `client_order_id` used before is a retry: the bytes signed for it are sent again, and
  nothing new is signed, unless they can never execute. An order without one gets a random
  one, which the errors name.

  Raises:
    ValueError: The order or its settings are malformed, or its client order id is
      another order's.
    NotImplementedError: The order is not a `MARKET` one.
    LeverageNotSet: The order opens, and no leverage was set.
    OrderRejected: The contract or the node refused the order, and nothing was sent; or
      the order was cancelled.
    ApiError: Nothing was sent: an earlier order is unresolved, and this one could open a
      hedge or close a position twice; the node refused a read; or there is no price.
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
  named = order.get('client_order_id')
  placement = Placement(
    symbol=symbol,
    qty=qty,
    price=price,
    client_id=named or random_client_order_id(),
    closes=None,
  )
  market, sender = await pair_of(shared, symbol), shared.sender
  async with sender.routes[symbol]:
    # A send outlives a cancelled caller, who no longer holds the route: once it is
    # answered, the order is in `sent`.
    async with sender.lock:
      pass
    sent = await find_sent(shared, placement) if named else None
    if sent is not None:
      check_retry(sent, placement, reduce_only=reduce_only)
      await sender.resend(sent)
    else:
      pair = market['pairIndex']
      state = await settled_state(shared, symbol, pair=pair)
      position = closable(shared, symbol, state, pair=pair, qty=qty)
      if position is not None:
        placement = replace(placement, closes=position.index)
      elif reduce_only:
        raise OrderRejected(f'gTrade {symbol}: there is no position to close')
      call = await build(
        shared, placement, market=market, state=state, position=position
      )
      sent = await send(shared, call, placement=placement)
  return response_of(sent)


async def send(
  shared: Shared, call: TransactionRequest, *, placement: Placement | None = None
) -> Sent:
  """Sign and send a call. A transaction whose outcome is unknown is looked for first: if
  it ran, the next one counts on from it."""
  for held in shared.sender.unknown():
    await land(shared, held)
  return await shared.sender.send(call, placement=placement)


async def find_sent(shared: Shared, placement: Placement) -> Sent | None:
  """The order already sent under a client order id, by this client or, lately, by an
  earlier one; `None` when there is none that ran or still can.

  Raises:
    ValueError: An earlier client used the id for another order.
    ApiError: The node refused to search for the orders of an earlier client.
    NetworkError: It could not be reached, or its logs are behind.
  """
  sender = shared.sender
  sent = sender.find_client_id(placement.client_id)
  if sent is not None and sent.tried:
    await refresh(shared, sent)
    if not sender.is_dead(sent):
      return sent
  found = await sender.sent_before(placement.client_id, shared.require_address())
  if found is not None:
    order, asked = found
    if asked != reference_of(placement)[8:]:
      raise ValueError(
        'The client_order_id is already that of another order, placed in transaction '
        f'{order.transaction}'
      )
    sent = adopt(shared, order, placement)
    await refresh(shared, sent)
    return sent
  elif sent is not None and sent.order is not None:
    # The search found it: it was taken for one that never ran.
    await refresh(shared, sent)
    return sent


def adopt(shared: Shared, order: PlacedOrder, placement: Placement) -> Sent:
  """Follow an order that an earlier client placed."""
  sent = Sent(
    nonce=None,
    transaction=SignedTransaction(raw='', hash=order.transaction),
    placement=placement,
    tried=True,
  )
  sent.place(order)
  shared.sender.sent.append(sent)
  return sent


def check_retry(sent: Sent, placement: Placement, *, reduce_only: bool):
  """Check that an order sent before is the one asked for now.

  Raises:
    ValueError: It is another one, or it opens a position and may only close.
  """
  before = sent.placement
  if before is None or replace(before, closes=None) != placement:
    raise ValueError(f'The client_order_id is already that of gTrade {sent}')
  opens = before.closes is None and sent.nonce is not None
  if isinstance(sent.outcome, Filled):
    opens = sent.outcome.opened
  if reduce_only and opens:
    raise ValueError(f'gTrade {sent} opens a position: it was sent without reduce_only')


def response_of(sent: Sent) -> OrderResponse:
  """The placement's answer.

  Raises:
    OpenInterestCapped: The order was cancelled at the market's open-interest cap.
    OrderRejected: The order was cancelled, filling nothing.
  """
  outcome = sent.outcome
  if isinstance(outcome, Canceled):
    capped = outcome.reason == 'EXPOSURE_LIMITS'
    kind = OpenInterestCapped if capped else OrderRejected
    raise kind(f'gTrade cancelled {sent}: {outcome.reason or "it timed out"}')
  return OrderResponse(
    id=sent.transaction.hash,
    details={'transaction': sent.transaction.hash, 'outcome': outcome},
    filled_qty=None if outcome is None else outcome.size,
  )


async def cancel_order(shared: Shared, id: str) -> object:
  """Cancel an order by id, and wait until it is: the cancel is a transaction too. A market
  order that timed out gets its collateral back this way.

  Raises:
    OrderNotFound: The order is unknown or done.
    BadRequest: The order waits for the oracle, and is too young to cancel.
    ApiError: The order may have been sent, and nothing on the chain can be cancelled yet;
      or the contract or the node refused the cancel.
    NetworkError: The cancel may have been sent, or was not mined in time.
  """
  shared.require_agent()
  contract = shared.client.contract
  named = NAMED.fullmatch(id)
  if named is not None and named[1] == 'trade':
    index = int(named[2])
    state = await read_state(shared)
    if all(row.index != index or row.kind == 'position' for row in state.trades):
      raise OrderNotFound(f'gTrade has no resting order {id}')
    return await send_cancel(
      shared, contract.cancel_open_order(state, index=index), id=id
    )
  sent = shared.sender.find(id)
  if sent is not None:
    await refresh(shared, sent)
    if not sent.tried or sent.over or shared.sender.is_dead(sent):
      raise OrderNotFound(f'gTrade {sent} was not sent, or is done')
    elif sent.order is None:
      raise ApiError(f'gTrade {sent} may have been sent, and cannot be cancelled yet')
    index = sent.order.index
  elif named is not None:
    index = int(named[2])
  else:
    order = await placed_elsewhere(shared, id)
    if order is None:
      raise OrderNotFound(f'gTrade has no order {id}')
    index = order.index
  state = await read_state(shared)
  for row in state.pending:
    if row.index == index:
      age = state.block - row.created_block
      if age < state.timeout_blocks:
        raise BadRequest(
          f'gTrade order {id} waits for the oracle: it can be cancelled in '
          f'{state.timeout_blocks - age} blocks'
        )
      call = contract.cancel_after_timeout(state, order_index=index)
      return await send_cancel(shared, call, id=id)
  raise OrderNotFound(f'gTrade order {id} is done')


async def send_cancel(shared: Shared, call: TransactionRequest, *, id: str) -> object:
  """Send a cancel, and wait until it is mined."""
  try:
    cancel = await send(shared, call)
  except OrderRejected as exc:
    raise ApiError('The cancel was not sent', *exc.args) from exc
  loop = asyncio.get_running_loop()
  deadline = loop.time() + CANCEL_WAIT
  for delay in delays():
    await land(shared, cancel)
    if cancel.refused:
      raise OrderNotFound(f'gTrade order {id} was done before its cancel')
    elif cancel.landed:
      return {'transaction': cancel.transaction.hash}
    elif loop.time() >= deadline:
      break
    await asyncio.sleep(delay)
  raise NetworkError(
    f'The cancel of gTrade order {id} was sent, but is not mined yet '
    f'(transaction {cancel.transaction.hash})'
  )


async def cancel_open_orders(shared: Shared, symbol: str) -> Sequence[object]:
  """Cancel every resting order on a market. A market order is left alone: it fills or
  fails by itself, and `cancel_order` ends one that timed out.

  Raises:
    Error: A cancel failed, as in `cancel_order`, and every other one was tried. Of several
      errors, `OrderNotFound` is raised only when there is no other: that order is gone.
  """
  rows = [
    row for row in await open_orders(shared, symbol) if row.id.startswith('trade:')
  ]
  results = await asyncio.gather(
    *[cancel_order(shared, row.id) for row in rows], return_exceptions=True
  )
  cancelled = [result for result in results if not isinstance(result, BaseException)]
  failures = [result for result in results if isinstance(result, BaseException)]
  for failure in failures:
    log.warning('gTrade %s: a cancel failed', symbol, exc_info=failure)
  if failures:
    raise min(failures, key=lambda failure: isinstance(failure, OrderNotFound))
  return cancelled
