"""Cancelling limit and stop orders. GMX first takes the request, and drops the order seconds
later."""

import asyncio
import logging
from dataclasses import replace
from datetime import datetime, timezone

from typing_extensions import Sequence
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  BadRequest,
  Error,
  NetworkError,
  OrderNotFound,
  OrderRejected,
  RateLimited,
)

from ..core import Shared, wrap_exceptions
from ..sent import LIFETIME
from . import lookup, prepare, transactions
from .common import Route
from .fee import check_fee, fee_of

log = logging.getLogger(__name__)

CANCEL_WAIT = 30.0
"""Seconds a cancel may take to show on the chain: GMX delays it on purpose."""


async def cancel_order(shared: Shared, symbol: str, *, id: str, route: Route) -> object:
  """Cancel a limit or stop order, and wait until it is: GMX first takes the request, and
  drops the order seconds later. The errors are those of `GMXPerpMarket.cancel_order`."""
  shared.require_key()
  own = route == 'rpc'
  pool = await (shared.chain_pool if own else shared.market)(symbol)
  waiting = any(
    sent.key == id and sent.end is None and sent.placement.symbol == symbol
    for sent in shared.sent.values()
  )
  kinds = [
    row['order']['numbers']['orderType']
    for row in await shared.orders()
    if row['orderKey'] == id and row['order']['addresses']['market'] == pool.address
  ]
  if not kinds and waiting:
    waiting = await lookup.end_of(shared, id) is None
  if waiting or any(kind in lookup.MARKET_ORDERS for kind in kinds):
    raise BadRequest(
      f'GMX order {id} is a market order: GMX does not cancel one for 300 seconds, and '
      'executes or cancels it by itself, normally in seconds'
    )
  if not kinds:
    if await lookup.just_created(shared, pool, id):
      raise ApiError(
        f'GMX order {id} is seconds old and not among the open ones: the node may not '
        'show it yet, or it just ended. Nothing was sent, try again'
      )
    raise OrderNotFound(f'GMX has no open order {id} on {shared.market_id(symbol)}')
  if own:
    await transactions.send_cancel(shared, id)
    return await wait_cancelled(shared, id)
  try:
    await send_cancel(shared, id)
  except BadRequest as error:
    # It ended, or is so new that GMX's API does not know it yet.
    try:
      end = await lookup.end_of(shared, id)
    except Error as unread:
      log.warning('GMX order %s was not looked up: %s', id, unread)
      end = None
    if end is not None:
      shared.forget_account()
      raise OrderNotFound(f'GMX order {id} was over before the cancel') from error
    raise ApiError(
      f'GMX refused to cancel {id}, which may still be open: {error}'
    ) from error
  return await wait_cancelled(shared, id)


@wrap_exceptions
async def send_cancel(shared: Shared, id: str):
  """Sign the cancel of an order and send it once."""
  client, owner = shared.client, shared.require_key()
  prepare_cancel = client.api.orders.txns.prepare_cancel
  quote = await shared.call(
    lambda: prepare_cancel({'mode': 'express', 'from': owner, 'orderIds': [id]})
  )
  # A cancel has nothing for a keeper to execute.
  fee = replace(await fee_of(shared, quote), execution=0)
  try:
    check_fee(shared, fee, order='the cancel', weth=None)
    await prepare.check_funds(shared, change=None, fee=fee)
  except OrderRejected as error:  # Of the cancel: the order is still open.
    raise ApiError('The cancel was not sent', *error.args) from error
  signed = client.sign(
    {'cancelOrderKeys': [id]},
    fee=fee.signed(shared),
    oracle_tokens=[shared.network.collateral_address, shared.network.weth],
    delayed='delayedOrderChange' in quote,
    request_id=quote['requestId'],
    deadline=datetime.now(timezone.utc) + LIFETIME,
  )
  try:
    await shared.submit(signed)
  except (BadRequest, AuthError, RateLimited):  # It refused the cancel.
    raise
  except Error as error:
    log.warning('Whether GMX has the cancel of %s is unknown: %s', id, error)


async def wait_cancelled(shared: Shared, id: str) -> object:
  """Wait until an order is cancelled, and return the event.

  Raises:
    OrderNotFound: It was executed first.
    NetworkError: Neither was seen in `CANCEL_WAIT`.
  """
  loop = asyncio.get_running_loop()
  limit = loop.time() + CANCEL_WAIT
  while True:
    try:
      end = await lookup.end_of(shared, id)
    except Error as error:
      log.warning('GMX order %s was not looked up, trying again: %s', id, error)
      end = None
    if end is not None:
      shared.forget_account()
      if end['eventName'] == 'OrderExecuted':
        raise OrderNotFound(f'GMX order {id} was executed before the cancel')
      return end
    if loop.time() > limit:
      raise NetworkError(
        f'Whether GMX order {id} was cancelled is unknown: its end was not seen in '
        f'{CANCEL_WAIT:.0f} seconds. It may still execute'
      )
    await asyncio.sleep(lookup.POLL)


async def cancel_open_orders(
  shared: Shared, symbol: str, *, route: Route
) -> Sequence[object]:
  """Cancel every limit and stop order on a market. A market order is left to end by
  itself, and logged.

  Raises:
    Error: A cancel failed, as in `cancel_order`, and every other one was tried. Of several
      errors, `OrderNotFound` is raised only when there is no other: that order is gone.
  """
  shared.require_key()
  own = route == 'rpc'
  address = (await (shared.chain_pool if own else shared.market)(symbol)).address
  kinds = {
    row['orderKey']: row['order']['numbers']['orderType']
    for row in await shared.orders()
    if row['order']['addresses']['market'] == address
  }
  for key, kind in kinds.items():
    if kind in lookup.MARKET_ORDERS:
      log.warning('GMX market order %s is left to end by itself', key)
  results = await asyncio.gather(
    *(
      cancel_order(shared, symbol, id=key, route=route)
      for key, kind in kinds.items()
      if kind in lookup.RESTING_ORDERS
    ),
    return_exceptions=True,
  )
  cancelled = [result for result in results if not isinstance(result, BaseException)]
  failures = [result for result in results if isinstance(result, BaseException)]
  for failure in failures:
    log.warning('A GMX order on %s was not cancelled: %s', symbol, failure)
  if failures:
    raise min(failures, key=lambda failure: isinstance(failure, OrderNotFound))
  return cancelled
