"""Where an order is: GMX's status for its key, the indexer for how it ended, and the chain
for what is open now."""

import asyncio
import logging
from datetime import datetime, timezone

from typing_extensions import Sequence
from typed_gmx.contracts.reader.get_account_orders import AccountOrder
from typed_gmx.core.contract_errors import revert_reason
from typed_gmx.indexer.trade_action import TradeAction
from typed_gmx.schemas import ContractPosition
from tribulnation.sdk.core import (
  ApiError,
  BadRequest,
  Error,
  OpenInterestCapped,
  OrderRejected,
)

from ..core import Shared
from ..network import Pool
from ..sent import ID_MARK, LAG, LIFETIME, Placement, Sent
from . import chain, transactions
from .account import one_position

log = logging.getLogger(__name__)

STATUS_WAIT = 5.0
"""Seconds GMX's API has to say if it knows an order that goes by the other route."""
SETTLE_WAIT = 10.0
"""Seconds a new order waits for the earlier one of its market to end."""
POLL = 0.5
"""Seconds between two looks at an order."""
MARKET_ORDERS = (2, 4)
"""The order types a keeper executes at once."""
RESTING_ORDERS = (3, 5, 6, 8)
"""Those that wait for a price: limit and stop orders, placed elsewhere."""
CAPPED = (
  'MaxOpenInterestExceeded',
  'InsufficientReserve',
  'InsufficientReserveForOpenInterest',
)
"""The contract errors that mean the market has no room."""


def request_id_of(row: AccountOrder) -> str | None:
  """The request ID an order on the chain was signed with, if it has one."""
  for data in row['order']['dataList']:
    if data.startswith(ID_MARK):
      return data.removeprefix(ID_MARK)[:32]


def taken(placement: Placement) -> ValueError:
  """The error for a client order ID that is another order's."""
  return ValueError(
    f'The client_order_id {placement.client_id} is already that of another GMX order'
  )


def track(shared: Shared, sent: Sent):
  """Keep a signed order under its client order ID, before it is sent.

  Raises:
    ValueError: Another market's order took the ID meanwhile.
  """
  id = sent.placement.client_id
  if id in shared.sent:
    raise taken(sent.placement)
  shared.sent[id] = sent


async def find_sent(
  shared: Shared, placement: Placement, *, slot: chain.Slot | None
) -> Sent | None:
  """The order already signed for a client order ID, by this client or by an earlier one,
  whatever its route; `None` when there is no trace of one. `slot` is the number that a new
  transaction would take, and `None` for an order that GMX's API would send.

  Raises:
    ValueError: The ID is another order's.
    Error: A read failed, so that there may be one.
  """
  sent = shared.sent.get(placement.client_id)
  if sent is not None:
    if sent.placement != placement:
      raise taken(placement)
    return sent
  request_id = placement.request_id(shared.require_key())
  now, after = datetime.now(timezone.utc), 0 if slot is None else slot.block
  made = {request_id_of(row): row['orderKey'] for row in await shared.orders()}
  # GMX's API does not know the orders of the other route.
  until = max(after, await chain.last_block(shared))
  made.update(await chain.past_orders(shared, until=until))
  if request_id in made:
    return adopt(shared, placement, request_id, deadline=now, key=made[request_id])
  elif any(id is not None and id[:16] == request_id[:16] for id in made):
    raise taken(placement)
  await chain.check_shown(shared, until=until)
  api_until = shared.started + LIFETIME + LAG
  status = shared.call(lambda: shared.client.api.orders.txns.status(request_id))
  try:
    status = await asyncio.wait_for(status, None if slot is None else STATUS_WAIT)
  except BadRequest:
    log.debug('GMX has no order with the request ID %s', request_id)
  except (Error, asyncio.TimeoutError) as error:
    if slot is None:
      raise
    elif now > api_until:
      log.warning("GMX's API was not asked for %s: %s", placement.client_id, error)
      return
    raise ApiError(
      f"GMX's API does not answer ({error}), and an order given to it before this client "
      f'started can get on the chain until {api_until:%H:%M:%S} UTC. Try again then'
    ) from error
  else:
    deadline = status['createdAt'] + LIFETIME
    return adopt(shared, placement, request_id, deadline=deadline, key=None)


def adopt(
  shared: Shared,
  placement: Placement,
  request_id: str,
  *,
  deadline: datetime,
  key: str | None,
) -> Sent:
  """Follow an order that an earlier client signed."""
  sent = Sent(
    placement=placement,
    request_id=request_id,
    signed=None,
    deadline=deadline,
    tried=True,
    key=key,
  )
  track(shared, sent)
  return sent


async def refresh(shared: Shared, sent: Sent):
  """Look once for the order's key, and with it for how it ended.

  Raises:
    ApiError: GMX has several orders for it.
  """
  if sent.key is None and sent.transaction is not None:
    await transactions.follow(shared, sent, sent.transaction)
  elif sent.key is None:
    sent.key = await find_key(shared, sent)
  if sent.key is not None:
    sent.signed = None
    if sent.end is None:
      sent.end = await end_of(shared, sent.key)
      if sent.end is not None:
        shared.forget_account()


async def find_key(shared: Shared, sent: Sent) -> str | None:
  """GMX's key of an order that is on the chain, by its request ID; `None` when GMX does
  not show it, which does not prove that it is not there."""
  client = shared.client
  try:
    status = await shared.call(lambda: client.api.orders.txns.status(sent.request_id))
  except BadRequest:
    log.debug('GMX does not know %s yet', sent)
  else:
    if status['status'] in ('relay_failed', 'relay_reverted'):
      sent.failure = status.get('error', {}).get('message') or status['status']
    keys = status.get('orderKeys') or []
    transaction = status.get('createdTxnHash') or status.get('txHash')
    if not keys and transaction is not None:
      rows = await shared.call(
        lambda: client.indexer.order({'createdTxnHash': {'_eq': transaction}})
      )
      owner = shared.require_address().lower()
      keys = [row['id'] for row in rows if row['account'].lower() == owner]
    if len(set(keys)) > 1:
      raise ApiError(f'GMX has several orders for {sent}: {keys}. Check the position')
    if keys:
      return keys[0]


def is_end(event: TradeAction) -> bool:
  """Whether an order is over with this event."""
  return event['eventName'] in ('OrderExecuted', 'OrderCancelled')


async def events_of(shared: Shared, key: str) -> Sequence[TradeAction]:
  """What happened to an order, newest first."""
  return await shared.call(
    lambda: shared.client.indexer.trade_action(
      {'orderKey': {'_eq': key}}, order_by=[{'timestamp': 'desc'}, {'logIndex': 'desc'}]
    )
  )


async def end_of(shared: Shared, key: str) -> TradeAction | None:
  """How an order ended; `None` while it did not, or GMX's indexer has not seen it."""
  return next((row for row in await events_of(shared, key) if is_end(row)), None)


async def just_created(shared: Shared, market_token: str, key: str) -> bool:
  """Whether GMX's indexer has an order of the wallet on this market as open, and so new
  that a node may not show it yet."""
  events = await events_of(shared, key)
  if not events or any(is_end(row) for row in events):
    return False
  first = events[-1]
  return (
    first['account'].lower() == shared.require_address().lower()
    and first['marketAddress'] == market_token
    and datetime.now(timezone.utc) - first['timestamp'] <= LAG
  )


def rejection_of(sent: Sent, end: TradeAction) -> OrderRejected | None:
  """The error for an order that was cancelled; `None` when it was executed."""
  if end['eventName'] == 'OrderCancelled':
    name, text = revert_reason(end['reasonBytes']) or (None, end['reason'])
    kind = OpenInterestCapped if name in CAPPED else OrderRejected
    note = ''
    if name == 'PriceImpactLargerThanOrderSize':
      note = (
        '. The pool is too unbalanced: a smaller size or a looser price does not help'
      )
    elif name == 'OrderNotFulfillableAtAcceptablePrice':
      note = ': the fill price and yours, in GMX units. It would have filled worse'
    return kind(
      f'{sent} was cancelled, nothing filled: {text or "GMX gives no reason"}{note}'
    )


async def settled_position(
  shared: Shared, pool: Pool, *, slot: chain.Slot | None
) -> ContractPosition | None:
  """The wallet's position on a market, once no order can change it: neither one of this
  client nor another market order of the wallet. One whose transaction has the number of
  `slot` can not: if it is mined, the new one is not.

  Raises:
    ApiError: One is still unresolved after `SETTLE_WAIT`, and nothing was sent.
    OrderRejected: The market has a long and a short open, or another collateral.
  """
  loop = asyncio.get_running_loop()
  end = loop.time() + SETTLE_WAIT
  while True:
    orders, positions = await asyncio.gather(
      shared.orders(), shared.positions(ttl=None)
    )
    own = [s for s in shared.sent.values() if s.placement.market_token == pool.address]
    unresolved = [str(s) for s in own if not s.settled and not in_slot(s, slot)]
    ended = {sent.key for sent in own if sent.end is not None}
    unresolved += [
      f'GMX order {row["orderKey"]}'
      for row in orders
      if row['order']['numbers']['orderType'] in MARKET_ORDERS
      and row['order']['addresses']['market'] == pool.address
      and row['orderKey'] not in ended
    ]
    try:
      position = one_position(shared, pool, positions)
    except NotImplementedError as error:
      raise OrderRejected(
        f"{error}: close it on GMX's app first. Nothing was sent"
      ) from error
    if not unresolved:
      if shows_last_fill(own, position):
        return position
      unresolved = ['The last fill is not in the position yet']
    if loop.time() > end:
      raise ApiError(
        f'An earlier order on {shared.market_id(pool.address)} is unresolved: '
        f'{", ".join(unresolved)}. Nothing was sent'
      )
    await asyncio.sleep(POLL)
    for sent in own:
      if not sent.settled:
        await refresh(shared, sent)


def in_slot(sent: Sent, slot: chain.Slot | None) -> bool:
  """Whether an order can only be made in place of the transaction that takes a slot."""
  own = sent.transaction
  taken = own is not None and slot is not None and own.nonce == slot.nonce
  return taken and sent.key is None


def shows_last_fill(own: Sequence[Sent], position: ContractPosition | None) -> bool:
  """Whether a position read from a node includes this client's last fill. After `LAG`,
  every node does."""
  fills = [
    sent.end
    for sent in own
    if sent.end is not None and sent.end['eventName'] == 'OrderExecuted'
  ]
  last = max(fills, key=lambda fill: fill['timestamp'], default=None)
  if last is None or datetime.now(timezone.utc) - last['timestamp'] > LAG:
    return True
  elif position is None:
    return not last['positionSizeInUsd']
  else:
    numbers = position['numbers']
    changed = max(numbers['increasedAtTime'], numbers['decreasedAtTime'])
    return changed >= last['timestamp']
