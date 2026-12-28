"""Positions, margin and leverage."""

from datetime import timedelta
from decimal import Decimal
import asyncio

from typed_ondo_perps.markets.list import PerpsMarket
from tribulnation.sdk.market import PerpCollateral, PerpPosition
from tribulnation.sdk.util import whole_leverage

from ..core import Shared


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
    shared.reads.forget(('leverage', market))
