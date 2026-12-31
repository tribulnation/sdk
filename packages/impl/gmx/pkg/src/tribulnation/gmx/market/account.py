"""Position, fees, leverage and what the wallet can still open."""

from datetime import timedelta
from decimal import Decimal

from typing_extensions import Sequence
from typed_gmx.schemas import ContractPosition
from tribulnation.sdk.core import LeverageNotSet
from tribulnation.sdk.market import Fees, PerpPosition

from ..core import Shared
from ..network import COLLATERAL_DECIMALS, USD_DECIMALS, Listing, Pool, scaled


def taker_fee(listing: Listing) -> int:
  """The most a fill pays, with 30 decimals: GMX has a lower rate for an order that makes
  longs and shorts more even."""
  return max(
    listing.config['positionFeeFactorForBalanceWasImproved'],
    listing.config['positionFeeFactorForBalanceWasNotImproved'],
  )


async def fees(shared: Shared, market_token: str, *, refetch: bool) -> Fees:
  """The market's higher rate, for every fill."""
  rate = scaled(
    taker_fee(await shared.market(market_token, refetch=refetch)), USD_DECIMALS
  )
  return Fees.symmetric(maker=rate, taker=rate)


def one_position(
  shared: Shared, pool: Pool, rows: Sequence[ContractPosition]
) -> ContractPosition | None:
  """The one among the wallet's positions that is on a market.

  Raises:
    NotImplementedError: A long and a short are open, or one has another collateral.
  """
  rows = [row for row in rows if row['addresses']['market'] == pool.address]
  id, network = shared.market_id(pool.address), shared.network
  if any(
    row['addresses']['collateralToken'] != network.collateral_address for row in rows
  ):
    raise NotImplementedError(f'{id} has a position not in {network.collateral}')
  if len(rows) > 1:
    raise NotImplementedError(f'{id} has a long and a short open')
  if rows:
    return rows[0]


def position_of(pool: Pool, row: ContractPosition) -> PerpPosition:
  """A position with the average price of its fills. GMX keeps the price impact of what
  opened it apart, in tokens: `pendingImpactAmount`."""
  numbers = row['numbers']
  side = 1 if row['flags']['isLong'] else -1
  opened = numbers['sizeInTokens'] + side * numbers['pendingImpactAmount']
  return PerpPosition(
    size=side * pool.qty(numbers['sizeInTokens']),
    entry_price=scaled(numbers['sizeInUsd'], USD_DECIMALS) / pool.qty(opened),
  )


async def perp_position(
  shared: Shared, market_token: str, *, ttl: timedelta | None
) -> PerpPosition:
  """The wallet's position on a market, flat when there is none."""
  pool = await shared.pool(market_token)
  row = one_position(shared, pool, await shared.positions(ttl=ttl))
  return PerpPosition() if row is None else position_of(pool, row)


def max_leverage(listing: Listing) -> Decimal:
  """The highest leverage a position opens at. GMX's own figure is rounded, and on some
  markets above what its contracts take."""
  figure = max(tier['maxLeverage'] for tier in listing.market['leverageTiers'])
  factor = listing.config['minCollateralFactor']
  return min(scaled(figure, 4), Decimal(10**USD_DECIMALS) / factor)


def leverage(shared: Shared, market_token: str) -> Decimal:
  """The leverage set on a market.

  Raises:
    LeverageNotSet: None was set since this client started.
  """
  value = shared.leverages.get(market_token)
  if value is None:
    raise LeverageNotSet(f'Set the leverage of {shared.market_id(market_token)} first')
  return value


async def set_leverage(shared: Shared, market_token: str, leverage: Decimal):
  """Keep the leverage a market opens at.

  Raises:
    ValueError: It is not positive, or above the market's maximum.
  """
  most = max_leverage(await shared.market(market_token))
  if not leverage.is_finite() or not 0 < leverage <= most:
    raise ValueError(
      f'{shared.market_id(market_token)} takes a leverage up to {most:.2f}, not {leverage}'
    )
  shared.leverages[market_token] = leverage


async def spendable(shared: Shared, *, ttl: timedelta | None) -> Decimal:
  """The USDC in the wallet that orders can use: the smaller of its balance and what GMX
  may take."""
  balances = await shared.balances(ttl=ttl)
  usdc = min(
    balances[shared.network.collateral_address], await shared.allowance(ttl=ttl)
  )
  return scaled(usdc, COLLATERAL_DECIMALS)


async def available_notional(
  shared: Shared, market_token: str, *, ttl: timedelta | None
) -> Decimal:
  """What the wallet's USDC can open at the leverage set, with two `max_order_fee` put
  aside. The position fee comes on top of the collateral."""
  multiple = leverage(shared, market_token)
  rate = scaled(taker_fee(await shared.market(market_token)), USD_DECIMALS)
  free = await spendable(shared, ttl=ttl) - 2 * shared.max_order_fee
  return max(free, Decimal(0)) / (1 / multiple + rate)
