"""Finding orders and how they ended, in the contract.

An order goes by the hash of its transaction, known before it is sent. The ones placed by
other programs that are still open go by their number: `order:9` for a market order that
waits for the oracle, `trade:4` for a limit or stop order that rests.
"""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import asyncio
import re

from typing_extensions import Sequence
from typed_gtrade import (
  Canceled,
  Filled,
  OpenTrade,
  PendingOrder,
  PlacedOrder,
  TraderState,
)
from tribulnation.sdk.core import ApiError, MissingData, NetworkError
from tribulnation.sdk.market import OrderState

from ..core import COLLATERAL_INDEX, Shared
from ..sender import LOOKBACK
from ..sent import Placement, Sent
from .common import market_id
from .prepare import UNITS

SETTLE_WAIT = 10.0
"""Seconds an order waits for the ones before it to fill or fail."""
POLL = 0.25
"""Seconds between the first two reads while waiting; then longer, up to `MAX_POLL`."""
MAX_POLL = 2.0
LAG = timedelta(minutes=1)
"""How long a sent transaction is waited for to land, and the longest a node is behind."""
TRIES = 5
"""How often the state is asked of a node that is behind, or does not answer."""
WINDOW = 10
"""The blocks in which an order usually ends, once placed, and the most that every node
searches at once."""
NAMED = re.compile(r'(order|trade):(\d+)')
"""The id of an order known by its number only."""


def delays() -> Iterator[float]:
  """How long to wait before each further read."""
  delay = POLL
  while True:
    yield delay
    delay = min(delay * 1.5, MAX_POLL)


async def read_state(shared: Shared) -> TraderState:
  """What the contract holds for the trader now, and never less than what was seen before.
  Every order sent here that it no longer has pending is over.

  Raises:
    ApiError: The node refuses the read.
    NetworkError: It stays out of reach, or behind a block already seen.
  """
  trader, sender = shared.require_address(), shared.sender
  read = shared.client.contract.state
  tries = delays()
  cause = NetworkError(f'The node is behind block {sender.block}, seen before')
  for _ in range(TRIES):
    try:
      state = await shared.call(lambda: read(trader, since=sender.state))
    except NetworkError as error:
      cause = error
    else:
      if state.block >= sender.block:
        break
    await asyncio.sleep(next(tries))
  else:
    raise cause
  sender.state, sender.block = state, state.block
  pending = {row.index for row in state.pending}
  for sent in sender.sent:
    if sent.order is not None and not sent.over:
      if sent.order.index in pending:
        sent.pending_at = state.block
      else:
        sent.over_at = state.block
        shared.reads.forget('positions')
        shared.reads.forget('account')
  return state


async def land(shared: Shared, sent: Sent):
  """See whether a transaction was mined, and which order it placed."""
  contract, hash = shared.client.contract, sent.transaction.hash
  receipt = await shared.call(lambda: contract.receipt(hash))
  if receipt is not None:
    shared.sender.block = max(shared.sender.block, int(receipt['blockNumber'], 16))
    order = contract.placed(receipt)
    sent.accepted = sent.landed = True
    if order is not None:
      sent.place(order)
    elif receipt['status'] != '0x1':
      sent.refused = True
    else:
      # A cancel, or an order in an event of an upgraded contract: how that one ends is
      # unknown, and the trader's state shows whether it is still pending.
      sent.over_at = int(receipt['blockNumber'], 16)
  elif (
    sent in shared.sender.unknown() or datetime.now(timezone.utc) - sent.signed_at > LAG
  ):
    await check_nonce(shared, sent)


async def check_nonce(shared: Shared, sent: Sent):
  """Give up a transaction whose nonce another one used, once the node has gone without
  it for `LAG` after that: no node is that far behind the state just read."""
  sender = shared.sender
  read = shared.client.transactions.nonce
  nonce = await shared.call(lambda: read(block=sender.block))
  now = datetime.now(timezone.utc)
  if sent.nonce is not None and nonce > sent.nonce:
    if sent.passed_at is None:
      sent.passed_at = now
    elif now - sent.passed_at > LAG:
      sender.give_up(sent)


async def land_all(shared: Shared, symbol: str):
  """See which of the orders sent on a market were mined."""
  for sent in shared.sender.placed(symbol):
    if not sent.landed:
      await land(shared, sent)


async def refresh(shared: Shared, sent: Sent):
  """Learn what became of an order sent here, unless it is known, and of every other
  transaction sent with its nonce: when one of them ran, the rest never will."""
  for each in shared.sender.same_nonce(sent):
    if not each.landed and not shared.sender.is_dead(each):
      await land(shared, each)
  if sent.order is not None and not sent.over:
    await read_state(shared)
  if sent.order is not None and sent.over_at is not None and sent.outcome is None:
    sent.outcome = await find_outcome(
      shared, sent.order, from_block=sent.pending_at, to_block=sent.over_at
    )


async def find_outcome(
  shared: Shared, order: PlacedOrder, *, from_block: int, to_block: int
) -> Filled | Canceled | None:
  """How an order that is over ended. Its event is nearly always in the first blocks, and
  every node searches a few."""
  result = shared.client.contract.result
  near = min(from_block + WINDOW - 1, to_block)
  found = await shared.call(lambda: result(order, from_block=from_block, to_block=near))
  if found is None and near < to_block:
    found = await shared.call(
      lambda: result(order, from_block=near + 1, to_block=to_block)
    )
  return found


async def settled_state(shared: Shared, symbol: str, *, pair: int) -> TraderState:
  """What the contract holds once the orders before this one on a market are over, whoever
  placed them. One that stays open for `SETTLE_WAIT`, or too long already, is left in it
  or in `sender.placed`."""
  sender = shared.sender
  loop = asyncio.get_running_loop()
  deadline, wait = loop.time() + SETTLE_WAIT, delays()
  while True:
    await land_all(shared, symbol)
    state = await read_state(shared)
    now = datetime.now(timezone.utc)
    if (
      loop.time() >= deadline
      or not any(
        sent.order is None and now - sent.signed_at < LAG
        for sent in sender.placed(symbol)
      )
      and not any(
        row.pair_index == pair
        and state.block - row.created_block <= state.timeout_blocks
        for row in state.pending
      )
    ):
      return state
    await asyncio.sleep(next(wait))


def ended(
  id: str, outcome: Filled | Canceled, *, placement: Placement | None
) -> OrderState:
  """An order that is over.

  Raises:
    ApiError: It was cancelled and not placed here: nothing says how much it was for.
  """
  if isinstance(outcome, Filled):
    filled = outcome.size if outcome.long == outcome.opened else -outcome.size
  else:
    filled = Decimal(0)
  if placement is not None:
    price, qty = placement.price, placement.qty
  elif isinstance(outcome, Filled):
    price, qty = outcome.price, filled
  else:
    raise ApiError(f'gTrade order {id} filled nothing: {outcome.reason or "timed out"}')
  return OrderState(
    id=id, price=price, qty=qty, filled_qty=filled, active=False, details=outcome
  )


def waiting(
  id: str, row: PendingOrder, state: TraderState, *, symbol: str
) -> OrderState:
  """A market order placed elsewhere that waits for the oracle.

  Raises:
    MissingData: The contract does not say how much it is for.
  """
  if row.kind == 'open' and row.price > 0:
    size = Decimal(row.collateral) / UNITS * row.leverage / row.price
    qty = size if row.long else -size
  else:
    qty = None
    for trade in state.trades:
      if trade.index == row.trade_index and row.kind in ('close', 'decrease'):
        part = Decimal(1)
        if row.kind == 'decrease':
          part = Decimal(row.collateral) / trade.collateral
        qty = trade.size * part * (-1 if trade.long else 1)
  if qty is None:
    raise MissingData(
      f'gTrade order {id} does not say its size',
      market_id=market_id(symbol),
      field='qty',
    )
  return OrderState(
    id=id, price=row.price, qty=qty, filled_qty=Decimal(0), active=True, details=row
  )


def resting(row: OpenTrade) -> OrderState:
  """A limit or stop order."""
  size = Decimal(row.collateral) / UNITS * row.leverage / row.open_price
  return OrderState(
    id=f'trade:{row.index}',
    price=row.open_price,
    qty=size if row.long else -size,
    filled_qty=Decimal(0),
    active=True,
    details=row,
  )


def sent_state(sent: Sent, placement: Placement, *, dead: bool) -> OrderState:
  """An order sent here, as last read.

  Raises:
    MissingData: It is over, and the node does not show how yet.
  """
  id = sent.transaction.hash
  if sent.outcome is not None:
    return ended(id, sent.outcome, placement=placement)
  if sent.over:
    raise MissingData(
      f'gTrade order {id} is over, and its event was not found: look at the position',
      market_id=market_id(placement.symbol),
      field='filled_qty',
    )
  return OrderState(
    id=id,
    price=placement.price,
    qty=placement.qty,
    filled_qty=Decimal(0),
    active=not dead,
    details=sent.order,
  )


async def query_order(shared: Shared, symbol: str, id: str) -> OrderState | None:
  """An order by id, open or done: the hash of its transaction, whoever sent it, or its
  number while it is open.

  Raises:
    ApiError: It was cancelled, and not placed by this client.
    MissingData: It is over, and the node does not show how yet.
  """
  sent = shared.sender.find(id)
  if sent is not None and sent.placement is not None:
    if sent.placement.symbol == symbol:
      await refresh(shared, sent)
      dead = not sent.tried or shared.sender.is_dead(sent)
      return sent_state(sent, sent.placement, dead=dead)
  elif NAMED.fullmatch(id):
    for row in await open_orders(shared, symbol):
      if row.id == id:
        return row
  else:
    order = await placed_elsewhere(shared, id)
    if order is not None:
      return await state_elsewhere(shared, symbol, id, order)


async def state_elsewhere(
  shared: Shared, symbol: str, id: str, order: PlacedOrder
) -> OrderState | None:
  """An order that another client placed, by the hash `id`; `None` when it still waits on
  another market.

  Raises:
    ApiError: It was cancelled.
    MissingData: It is over, and the node does not show how yet.
  """
  state = await read_state(shared)
  waits = [row for row in state.pending if row.index == order.index]
  if not waits:
    last = min(order.block + LOOKBACK - 1, state.block)
    outcome = await find_outcome(shared, order, from_block=order.block, to_block=last)
    if outcome is None:
      raise MissingData(
        f'gTrade order {id} is over, and its event was not found',
        market_id=market_id(symbol),
        field='filled_qty',
      )
    return ended(id, outcome, placement=None)
  elif waits[0].pair_index == (await shared.market(symbol))['pairIndex']:
    return waiting(id, waits[0], state, symbol=symbol)


async def placed_elsewhere(shared: Shared, hash: str) -> PlacedOrder | None:
  """The trader's order that a transaction placed; `None` when it placed none."""
  contract = shared.client.contract
  receipt = await shared.call(lambda: contract.receipt(hash))
  if receipt is not None:
    order = contract.placed(receipt)
    if order is not None and order.trader.lower() == shared.require_address().lower():
      return order


async def open_orders(shared: Shared, symbol: str) -> Sequence[OrderState]:
  """The trader's pending and resting orders on a market, in USDC."""
  pair = (await shared.market(symbol))['pairIndex']
  await land_all(shared, symbol)
  state = await read_state(shared)
  found: list[OrderState] = []
  for row in state.pending:
    if row.pair_index == pair:
      sent = shared.sender.find_index(row.index)
      if sent is not None and sent.placement is not None:
        found.append(sent_state(sent, sent.placement, dead=False))
      else:
        found.append(waiting(f'order:{row.index}', row, state, symbol=symbol))
  for row in state.trades:
    if (
      row.pair_index == pair
      and row.kind != 'position'
      and row.collateral_index == COLLATERAL_INDEX
    ):
      found.append(resting(row))
  return found
