"""Fees, resting orders, position, leverage and margin of the cross account, from its
state."""

from datetime import timedelta
from decimal import Decimal

from typing_extensions import Sequence
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.market import (
  Fees,
  OrderState,
  PerpCollateral,
  PerpPosition,
  RemainingPositionLimit,
)

from ..core import Shared
from .common import order_id, step_size
from .history import filled_at_rest


async def fees(shared: Shared, symbol: str, *, refetch: bool) -> Fees:
  """The market's rates times the account's multipliers."""
  market = await shared.market(symbol, refetch=refetch)
  state = await shared.state(ttl=None)
  return Fees.symmetric(
    maker=market['makerFee'] * state['makerFeeOverrideMultiplier'],
    taker=market['takerFee'] * state['takerFeeOverrideMultiplier'],
  )


async def open_orders(shared: Shared, symbol: str) -> Sequence[OrderState]:
  """The resting orders in a market, conditional ones left out.

  The state has only the part of an order that went to rest, and not its client order id.
  What an order filled on arrival is added when it was sent here.

  Phoenix shrinks a reduce-only order when the position shrinks, and keeps its initial size.
  So what is gone of one can be no fill, and its fills are read from the account's.
  """
  step = step_size(await shared.market(symbol))
  account = await shared.cross(ttl=None)
  # The orders of one market can come in several groups.
  rows = {
    order_id(row['priceUsd'], row['orderSequenceNumber']): row
    for group in (account.get('orders', []) if account else [])
    if group['symbol'] == symbol
    for row in group['orders']
    if not row.get('isConditionalOrder') and not row.get('isStopLoss')
  }
  gone = {
    id: (row['initialSizeLots'] - row['sizeRemainingLots']) * step
    for id, row in rows.items()
  }
  reducing = {id: size for id, size in gone.items() if size and rows[id]['reduceOnly']}
  if reducing:
    gone |= await filled_at_rest(shared, symbol, reducing)
  orders = list[OrderState]()
  for id, row in rows.items():
    sign = 1 if row['side'] == 'bid' else -1
    filled = gone[id] + shared.sender.filled_on_arrival(id)
    orders.append(
      OrderState(
        id=id,
        price=row['priceUsd'],
        qty=sign * (filled + row['sizeRemainingLots'] * step),
        filled_qty=sign * filled,
        active=True,
        details=row,
      )
    )
  return orders


async def perp_position(
  shared: Shared, symbol: str, *, ttl: timedelta | None
) -> PerpPosition:
  """The signed position; no row is flat. Phoenix writes -1 when no price would liquidate
  it."""
  step = step_size(await shared.market(symbol))
  account = await shared.cross(ttl=ttl)
  if account is not None:
    margin = account.get('margin')
    for row in account.get('positions', []):
      if row['symbol'] == symbol and row['basePositionLots']:
        found = margin['positions'].get(symbol) if margin else None
        price = found['liquidationPrice']['ui'] if found else None
        return PerpPosition(
          size=row['basePositionLots'] * step,
          entry_price=row['entryPriceUsd'],
          liquidation_price=price if price is not None and price > 0 else None,
        )
  return PerpPosition()


async def collateral(shared: Shared, *, ttl: timedelta | None) -> PerpCollateral:
  """The cross margin, one pool for every market.

  The equity is what Phoenix measures liquidation against, which discounts collateral that
  is not USDC. The leverage is the positions' notional over it.

  Raises:
    ApiError: Phoenix could not work the margin out.
  """
  account = await shared.cross(ttl=ttl)
  if account is None:
    zero = Decimal(0)
    return PerpCollateral(
      equity=zero,
      free_collateral=zero,
      initial_margin=zero,
      maintenance_margin=zero,
      leverage=zero,
      margin_mode='cross',
    )
  margin = account.get('margin')
  if margin is None:
    raise ApiError(f'Phoenix gave no margin: {account.get("marginError")}')
  equity, initial = margin['effectiveCollateral']['ui'], margin['initialMargin']['ui']
  notional = sum(
    (abs(p['positionValue']['ui']) for p in margin['positions'].values()), Decimal(0)
  )
  return PerpCollateral(
    equity=equity,
    free_collateral=max(equity - initial, Decimal(0)),
    initial_margin=initial,
    maintenance_margin=margin['maintenanceMargin']['ui'],
    leverage=notional / equity if equity > 0 else Decimal(0),
    margin_mode='cross',
  )


async def leverage(shared: Shared, symbol: str, *, ttl: timedelta | None) -> Decimal:
  """The most leverage the market gives a position of the size held."""
  market = await shared.market(symbol)
  size = abs((await perp_position(shared, symbol, ttl=ttl)).size)
  tiers = sorted(market['leverageTiers'], key=lambda tier: tier['maxSizeBaseLots'])
  for tier in tiers:
    if size <= tier['maxSizeBaseLots'] * step_size(market):
      return tier['maxLeverage']
  return tiers[-1]['maxLeverage']


async def remaining_position_limit(
  shared: Shared, symbol: str, *, ttl: timedelta | None
) -> RemainingPositionLimit:
  """The room under the market's open-interest cap, at the mark price: the same for
  everyone, in both directions."""
  market = await shared.market(symbol)
  stats = await shared.market_stats(symbol, ttl=ttl)
  cap = market['openInterestCapBaseLots'] * step_size(market)
  return RemainingPositionLimit.capped(
    max_notional=None,
    position=Decimal(0),
    remaining=(cap - stats['open_interest']) * stats['mark_price'],
  )
