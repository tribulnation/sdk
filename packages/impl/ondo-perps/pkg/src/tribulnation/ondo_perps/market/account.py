"""Positions, margin and leverage."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import asyncio

from typed_ondo_perps.markets.list import PerpsMarket
from tribulnation.sdk.core import NotSupported
from tribulnation.sdk.market import PerpCollateral, PerpPosition, RemainingPositionLimit
from tribulnation.sdk.util import whole_leverage

from ..core import Shared, missing


async def perp_position(
  shared: Shared, market: str, *, ttl: timedelta | None
) -> PerpPosition:
  """The signed position; no row is flat. Ondo Perps sends a liquidation price of zero
  when the margin covers any move."""
  for row in await shared.positions(ttl=ttl):
    if row['market'] == market:
      size = row['netQuantity']
      return PerpPosition(
        size=-size if row['direction'] == 'short' else size,
        entry_price=row['averageEntryPrice'],
        liquidation_price=row['liquidationPrice'] or None,
      )
  return PerpPosition()


async def collateral(shared: Shared, *, ttl: timedelta | None) -> PerpCollateral:
  """The account's one cross-margin wallet, whatever the market.

  Ondo Perps rounds the account's leverage to one decimal, so it is worked out from the
  positions' notional at the mark price.
  """
  margin, positions = await asyncio.gather(
    shared.margin(ttl=ttl), shared.positions(ttl=ttl)
  )
  equity = margin['marginBalance']
  notional = sum((p['notionalValue'] for p in positions), Decimal(0))
  return PerpCollateral(
    equity=equity,
    free_collateral=margin['availableMargin'],
    initial_margin=margin['usedMargin'],
    maintenance_margin=margin['maintenanceMarginRequirement'],
    leverage=notional / equity if equity > 0 else Decimal(0),
    margin_mode='cross',
  )


async def mark(shared: Shared, market: str, *, ttl: timedelta | None) -> Decimal:
  """The price that margins and limits positions.

  Raises:
    MissingData: Ondo Perps sent none for the market.
  """
  prices = await shared.mark_prices(ttl=ttl)
  if market in prices:
    return prices[market]['markPrice']
  raise missing(market, 'mark price')


async def margin_funding(
  shared: Shared, market: str, *, ttl: timedelta | None
) -> PerpCollateral:
  """The wallet, its free part lowered to what the account's leverage allows: nothing opens
  once every position's notional over the margin balance reaches the market's leverage.

  Raises:
    NotSupported: The free margin does not cover the position's own. Ondo Perps charges a
      closing order that is not at the mark, so not even closing is sure then.
  """
  held, positions, leverage, position, price = await asyncio.gather(
    collateral(shared, ttl=ttl),
    shared.positions(ttl=ttl),
    shared.leverage(market, ttl=ttl),
    perp_position(shared, market, ttl=ttl),
    mark(shared, market, ttl=ttl),
  )
  if held.free_collateral < abs(position.size) * price / leverage:
    raise NotSupported(
      f'No Ondo Perps margin snapshot of {market}: the free margin is less than what its '
      'position takes, so a closing order could be refused'
    )
  notional = sum((abs(p['notionalValue']) for p in positions), Decimal(0))
  allowed = held.equity - notional / leverage
  return replace(
    held, free_collateral=max(min(held.free_collateral, allowed), Decimal(0))
  )


async def margin_limits(
  shared: Shared, row: PerpsMarket, *, ttl: timedelta | None
) -> RemainingPositionLimit:
  """The room under the largest position, the bracket of the account's leverage and the
  open-interest cap, less what is held and what rests on each side.

  Raises:
    NotSupported: Trading is halted, or open interest is at its cap, where Ondo Perps
      refuses closing orders too.
  """
  market = row['market']
  if row['tradingState'] != 'TRADING' or row.get('disabled', False):
    raise NotSupported(f'No Ondo Perps margin snapshot of {market}: it is not trading')
  leverage, position, price, summary = await asyncio.gather(
    shared.leverage(market, ttl=ttl),
    perp_position(shared, market, ttl=ttl),
    mark(shared, market, ttl=ttl),
    shared.orders_summary(market, ttl=ttl),
  )
  brackets = [
    bracket['positionBracketUsd']
    for bracket in row['marginInfo']
    if bracket['maxLeverage'] >= leverage
  ]
  cap = min(row['maxPositionBaseSize'] * price, max(brackets, default=Decimal(0)))
  open_room = await open_interest_room(shared, row, ttl=ttl)
  resting = summary['restingOrdersSummary']

  def room(held: Decimal, orders: Decimal) -> Decimal:
    """What one side can still open, with `held` of it and `orders` resting."""
    # Of a position, the summary has the asks' size negative: an order's may be too.
    own = cap - (max(held, Decimal(0)) + abs(orders)) * price
    return max(own if open_room is None else min(own, open_room * price), Decimal(0))

  return RemainingPositionLimit(
    long=room(position.size, resting['bidsBaseSize']),
    short=room(-position.size, resting['asksBaseSize']),
  )


async def open_interest_room(
  shared: Shared, row: PerpsMarket, *, ttl: timedelta | None
) -> Decimal | None:
  """What the whole market can still open, in base units; `None` without a cap.

  Raises:
    NotSupported: Open interest is at its cap.
    MissingData: Ondo Perps sent none for the market.
  """
  cap, market = row.get('maxOpenInterestBaseSize'), row['market']
  if cap is not None:
    contracts = await shared.contracts(ttl=ttl)
    if market not in contracts:
      raise missing(market, 'open interest')
    room = cap - contracts[market]['openInterest']
    if room <= 0:
      raise NotSupported(
        f'No Ondo Perps margin snapshot of {market}: its open interest is at the cap, '
        'where closing orders are refused too'
      )
    return room


async def set_leverage(shared: Shared, row: PerpsMarket, leverage: Decimal):
  """Set the account's leverage on a perpetual; the next `leverage()` reads it afresh.

  Raises:
    ValueError: `leverage` is not a positive whole number, or is above the market's
      maximum.
    AuthError: The client has no API key.
    BadRequest: Ondo Perps refused it, as when the margin does not cover it.
  """
  value = whole_leverage(leverage)
  market = row['market']
  maximum = max(bracket['maxLeverage'] for bracket in row['marginInfo'])
  if value > maximum:
    raise ValueError(f'{market} allows leverage up to {maximum}, got {leverage}')
  try:
    await shared.call(
      lambda: shared.client.positions.set_leverage(market, leverage=str(value))
    )
  finally:  # a failed request may have changed it too
    shared.reads.forget(('leverage',))
    shared.reads.forget(('leverage', market))
