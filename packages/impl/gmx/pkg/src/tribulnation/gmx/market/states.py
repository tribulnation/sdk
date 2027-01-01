"""Orders as the SDK shows them: open ones from the chain, done ones from the indexer."""

import asyncio
from dataclasses import replace
from decimal import Decimal

from typing_extensions import Sequence
from typed_gmx.contracts.reader.get_account_orders import AccountOrder
from typed_gmx.indexer.trade_action import TradeAction
from typed_gmx.schemas import ContractPosition
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import OrderState

from ..core import Shared
from ..network import Pool
from ..sent import Sent
from .history import INCREASES
from .lookup import MARKET_ORDERS, RESTING_ORDERS, events_of, is_end, refresh


def state_of_sent(pool: Pool, sent: Sent, key: str) -> OrderState:
  """An order of this client, as it was asked for."""
  placement = sent.placement
  if sent.end is None:
    return OrderState(
      id=key,
      price=placement.price,
      qty=placement.qty,
      filled_qty=Decimal(0),
      active=True,
      details={'client_order_id': placement.client_id, 'request_id': sent.request_id},
    )
  else:
    state = state_of_event(pool, sent.end)
    return replace(state, price=placement.price, qty=placement.qty)


def state_of_event(pool: Pool, event: TradeAction) -> OrderState:
  """An order from the last thing that happened to it. The size of one that reduces is only
  known once it filled: GMX has it in USD, and for "all of it" a number without meaning."""
  opens = event['orderType'] in INCREASES
  side = 1 if event['isLong'] == opens else -1
  price = event['triggerPrice'] or event['acceptablePrice'] or 0
  executed = event['eventName'] == 'OrderExecuted'
  tokens = size = (event['sizeDeltaInTokens'] or 0) if executed else 0
  if opens and not executed and price:
    size = (event['sizeDeltaUsd'] or 0) // price
  return OrderState(
    id=event['orderKey'],
    price=pool.price(price),
    qty=pool.qty(side * size),
    filled_qty=pool.qty(side * tokens),
    active=not is_end(event),
    details=event,
  )


async def query_order(
  shared: Shared, market_token: str, *, id: str
) -> OrderState | None:
  """An order on a market by its key, open or done; `None` when GMX has none."""
  address, pool = shared.require_address(), await shared.pool(market_token)
  for sent in list(shared.sent.values()):
    if sent.key == id and sent.placement.market_token == market_token:
      await refresh(shared, sent)
      return state_of_sent(pool, sent, id)
  events = await events_of(shared, id)
  end = next((row for row in events if is_end(row)), None)
  if end is None:
    # The chain has the size left of an open order, and the indexer can be behind it.
    for order in await open_orders(shared, market_token):
      if order.id == id:
        return order
  last = end or next(iter(events), None)
  if (
    last is not None
    and last['account'].lower() == address.lower()
    and last['marketAddress'] == pool.address
  ):
    return state_of_event(pool, last)


async def open_orders(shared: Shared, market_token: str) -> Sequence[OrderState]:
  """The wallet's waiting and resting orders on a market, from the chain."""
  pool = await shared.pool(market_token)
  orders, positions = await asyncio.gather(shared.orders(), shared.positions(ttl=None))
  return [
    state_of(shared, pool, row, positions)
    for row in orders
    if row['order']['addresses']['market'] == pool.address
    and row['order']['numbers']['orderType'] in (*MARKET_ORDERS, *RESTING_ORDERS)
  ]


def state_of(
  shared: Shared,
  pool: Pool,
  row: AccountOrder,
  positions: Sequence[ContractPosition],
) -> OrderState:
  """An order on the chain. One that reduces has the part of the position it takes off:
  none without a position. Others have their size at their price.

  Raises:
    MissingData: It has no price.
  """
  order = row['order']
  numbers, is_long = order['numbers'], order['flags']['isLong']
  opens = numbers['orderType'] in INCREASES
  price = numbers['triggerPrice'] or numbers['acceptablePrice']
  if not price:
    id = shared.market_id(pool.address)
    raise MissingData(
      f'GMX order {row["orderKey"]} on {id} has no price', market_id=id, field='price'
    )
  if opens:
    tokens = numbers['sizeDeltaUsd'] // price
  else:
    tokens = 0
    for position in positions:
      same = (
        position['addresses']['market'] == pool.address
        and position['addresses']['collateralToken']
        == order['addresses']['initialCollateralToken']
        and position['flags']['isLong'] == is_long
      )
      if same:
        held = position['numbers']
        size = min(numbers['sizeDeltaUsd'], held['sizeInUsd'])
        tokens = held['sizeInTokens'] * size // held['sizeInUsd']
  return OrderState(
    id=row['orderKey'],
    price=pool.price(price),
    qty=pool.qty(tokens if is_long == opens else -tokens),
    filled_qty=pool.qty(0),
    active=True,
    details=row,
  )
