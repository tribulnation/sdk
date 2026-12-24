"""Finding orders, and the positions they leave.

An order's id is a prediction until its transaction lands, so an order this client sent is
recognised by its transaction hash, or by when it was prepared.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import asyncio
import logging

from typing_extensions import Literal, Sequence
from typed_gtrade.trading.schemas import Order as VenueOrder, Position
from tribulnation.sdk.core import ApiError, BadRequest, Error, MissingData
from tribulnation.sdk.market import OrderState

from ..core import COLLATERAL, Shared, error_code
from ..sender import Placement, Sent
from .common import market_id, signed

log = logging.getLogger(__name__)

SETTLE_WAIT = 10.0
"""Seconds an order waits for the ones before it to fill and to show in positions."""
POLL = 0.25
"""Seconds between reads while waiting."""
REPORT_AGAIN = 5.0
"""Seconds before the venue is told again of a transaction it does not show: it takes 60
writes per minute."""
LAG = timedelta(minutes=1)
"""How long positions may miss a fill, and an order may take to fill."""
FINAL = frozenset({'filled', 'rejected', 'canceled'})
"""Statuses an order never leaves. A `timed_out` one can still fill until reclaimed."""


def is_final(order: VenueOrder) -> bool:
  """Whether the order can no longer fill."""
  return order['status'] in FINAL or (
    order['status'] == 'timed_out' and order.get('reclaimTxHash') is not None
  )


async def latest_orders(shared: Shared) -> Sequence[VenueOrder]:
  """The trader's open orders, then the newest ones placed through the API."""
  trader = shared.require_account()
  account = shared.client.trading.account
  opened, page = await asyncio.gather(
    shared.call(lambda: account.orders(trader)),
    shared.call(lambda: account.order_history(address=trader)),
  )
  return [*opened, *page['data']]


async def find_order(shared: Shared, sent: Sent) -> VenueOrder | None:
  """The venue's record of an order sent here, under the id last known, else among
  the latest orders. `None` settles nothing. A record without a hash is passed
  over: the order may have landed under another id."""
  row = await get_order(shared, sent.order['id'])
  if row is not None and row['txHash'] is not None and sent.is_order(row):
    return row
  for row in await latest_orders(shared):
    if row['txHash'] is not None and sent.is_order(row):
      return row


async def get_order(shared: Shared, id: str) -> VenueOrder | None:
  """An order by id; `None` when the venue has none."""
  try:
    return await shared.call(lambda: shared.client.trading.orders.get(id))
  except BadRequest as exc:
    if error_code(exc) != 'ORDER_NOT_FOUND':
      raise


async def refresh(shared: Shared, sent: Sent):
  """Read an order sent here again, unless its last answer was final, with every other
  one sent with its nonce: when one of them ran, the rest never will. A cancel ran once it
  is mined, whatever became of its order."""
  for each in shared.sender.same_nonce(sent):
    if each.placement is None:
      if not each.landed:
        found = await shared.sender.look_up(each)
        each.landed = found is not None and found['blockNumber'] is not None
      continue
    if is_final(each.order) or shared.sender.is_dead(each):
      continue
    created = True
    if each.accepted and not each.landed:
      created = await report(shared, each)
      if each.landed:
        continue
    row = await find_order(shared, each)
    if row is not None:
      seen(shared, each, row)
    if not created and not each.landed:
      named = await get_order(shared, each.order['id'])
      if named is not None and each.is_order(named):
        # Mined without creating an order: it used its nonce, and filled nothing. When
        # the id went to another order, the venue may have answered about that one.
        each.landed = each.refused = True


async def report(shared: Shared, sent: Sent) -> bool:
  """Tell the venue the hash of a transaction the node has, at most every `REPORT_AGAIN`:
  it then checks what the transaction did, which it may have been too early for before.
  The order is on its way, so a failure is only logged.

  Returns:
    False when the venue says that the transaction was mined without creating the order.
  """
  now = asyncio.get_running_loop().time()
  if sent.reported_at is not None and now - sent.reported_at < REPORT_AGAIN:
    return True
  sent.reported_at = now
  id = sent.order['id']
  try:
    order = await shared.call(
      lambda: shared.client.trading.orders.submit(id=id, tx_hash=sent.transaction.hash)
    )
    if sent.is_order(order):
      seen(shared, sent, order)
    return True
  except Error as exc:
    log.warning('gTrade %s was sent, but not reported', sent, exc_info=True)
    return error_code(exc) != 'SUBMISSION_MISMATCH'


def seen(shared: Shared, sent: Sent, order: VenueOrder):
  """Keep what the venue says of an order sent here."""
  timed_out = order['status'] == 'timed_out' and not is_final(order)
  if timed_out and sent.order['status'] != 'timed_out':
    log.warning(
      'gTrade %s timed out: cancel_order gets its collateral back, and until then it '
      'can still fill',
      sent,
    )
  sent.order = order
  if order['status'] not in ('prepared', 'expired'):
    sent.landed = True
    sent.ids.add(order['id'])
  shared.reads.forget('positions')
  shared.reads.forget('account')


def state_of(order: VenueOrder, sent: Sent | None = None, *, dead: bool) -> OrderState:
  """An order as the SDK reports it; `sent` when this client placed it.

  Raises:
    ApiError: The order closes a position and was placed elsewhere: the venue does not
      say whether its side is the position's.
    MissingData: The order has no price, or filled without saying how much.
  """
  placement = None if sent is None else sent.placement
  if placement is not None:
    side: Literal['long', 'short'] = 'long' if placement.qty > 0 else 'short'
  elif order['reduceOnly']:
    raise ApiError(
      f'gTrade does not say whether closing order {order["id"]} buys or sells'
    )
  else:
    side = order['side']
  price, fill = order['price'], order['fill']
  if price is None and placement is not None:
    price = placement.price  # the venue gives a close none
  if price is None or (order['status'] == 'filled' and fill is None):
    field = 'price' if price is None else 'fill'
    raise MissingData(
      f'gTrade order {order["id"]} has no {field}',
      market_id=market_id(order['market']),
      field=field,
    )
  expired = order['status'] == 'expired' and sent is None
  return OrderState(
    id=order['id'],
    price=price,
    qty=signed(side, order['size']),
    filled_qty=Decimal(0) if fill is None else signed(side, fill['size']),
    active=not (dead or expired or is_final(order)),
    details=order,
  )


async def query_order(shared: Shared, symbol: str, id: str) -> OrderState | None:
  """An order by id, open or done, or by transaction hash when this client sent it.
  `None` only when it cannot exist: an order this client sent is also looked up under the
  id the venue may have changed it to, and one that may still execute is active.

  Raises:
    ApiError: The id names two orders sent here, among others.
  """
  shared.require_account()
  sent = shared.sender.find(id)
  if sent is not None:
    await refresh(shared, sent)
    if sent.order['market'] == symbol:
      dead = not sent.tried or shared.sender.is_dead(sent)
      return state_of(sent.order, sent, dead=dead)
  else:
    order = await get_order(shared, id)
    if order is not None and order['market'] == symbol:
      sent = shared.sender.find_order(order)
      if sent is not None:
        seen(shared, sent, order)
      return state_of(
        order, sent, dead=sent is not None and shared.sender.is_dead(sent)
      )


async def market_orders(shared: Shared, symbol: str) -> Sequence[VenueOrder]:
  """The venue's pending and resting USDC orders on a market."""
  trader = shared.require_account()
  rows = await shared.call(lambda: shared.client.trading.account.orders(trader))
  return [
    row for row in rows if row['market'] == symbol and row['collateral'] == COLLATERAL
  ]


async def open_orders(shared: Shared, symbol: str) -> Sequence[OrderState]:
  """The trader's pending and resting orders on a market."""
  rows = await market_orders(shared, symbol)
  return [state_of(row, shared.sender.find_order(row), dead=False) for row in rows]


async def pending_elsewhere(shared: Shared, symbol: str) -> Sequence[VenueOrder]:
  """The orders on a market, of any collateral, that this client did not send and that
  positions may not show yet: another program's, or its own from before a restart."""
  return [
    row
    for row in await latest_orders(shared)
    if row['market'] == symbol
    and may_be_unseen(row)
    and shared.sender.find_order(row) is None
  ]


def may_be_unseen(order: VenueOrder) -> bool:
  """Whether an order placed elsewhere may fill, or has filled so recently that positions
  may miss it. One that was sent, but that the venue has not seen on the chain within
  `LAG`, never got there."""
  fill = order['fill']
  changed = order['updatedAt'] if fill is None else fill['timestamp']
  recent = datetime.now(timezone.utc) - changed < LAG
  if order['status'] in ('prepared', 'expired'):
    return order['type'] == 'market' and order['txHash'] is not None and recent
  elif order['status'] == 'filled':
    return recent
  else:
    return order['status'] in ('pending', 'timed_out') and not is_final(order)


def is_shown(sent: Sent, placement: Placement, sizes: dict[str, Decimal]) -> bool:
  """Whether positions of these `sizes` include what a filled order did. A fill older
  than `LAG` counts as shown: its position may have closed since."""
  fill = sent.order['fill']
  id = placement.closes or (None if fill is None else fill['positionId'])
  if fill is not None and datetime.now(timezone.utc) - fill['timestamp'] > LAG:
    return True
  elif id is None:
    return sizes != placement.sizes
  else:
    return sizes.get(id) != placement.sizes.get(id)


async def settled_positions(shared: Shared, symbol: str) -> Sequence[Position]:
  """The trader's positions on a market, once they show what this client's orders did.
  Orders that stay unresolved for `SETTLE_WAIT` are left in `sender.placed`."""
  sender = shared.sender
  loop = asyncio.get_running_loop()
  deadline = loop.time() + SETTLE_WAIT
  while True:
    for sent in sender.placed(symbol):
      await refresh(shared, sent)
    rows = await shared.positions(ttl=None)
    positions = [row for row in rows if row['market'] == symbol]
    sizes = {row['id']: row['size'] for row in positions}
    for sent in sender.placed(symbol):
      if sent.placement is not None and is_final(sent.order):
        filled = sent.order['status'] == 'filled'
        sent.settled = not filled or is_shown(sent, sent.placement, sizes)
      else:
        sent.settled = sender.is_dead(sent)
    now = datetime.now(timezone.utc)
    recent = [
      sent
      for sent in sender.placed(symbol)
      if is_final(sent.order) or now - sent.signed_at < LAG
    ]
    if not recent or loop.time() >= deadline:
      return positions
    await asyncio.sleep(POLL)
