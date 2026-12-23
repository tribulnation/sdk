"""Fees, position, leverage and what the account can still open."""

from datetime import timedelta
from decimal import Decimal
import asyncio

from tribulnation.sdk.core import ApiError, LeverageNotSet, MissingData
from tribulnation.sdk.market import Fees, PerpPosition, RemainingPositionLimit

from ..core import COLLATERAL, MARKETS_TTL, Shared
from .common import market_id, signed

LEVERAGE_STEP = Decimal('0.001')
"""The precision a leverage has on chain."""
CAP_SCALE = Decimal(10) ** 10
"""Units per USDC in the open-interest caps, and in the open interest beside them."""
TOKEN_SCALE = Decimal(10) ** 18
"""Units per base unit in the open interest counted in the traded asset."""


async def fees(shared: Shared, symbol: str, *, refetch: bool) -> Fees:
  """The trader's rates on a market: the market's, times the trader's fee tier unless
  the pair skips it.

  Not included: the spread and the price impact, which are in the fill price, and the
  fee floor, by which a position under `minPositionSizeUsd` pays the fee of one that
  size. Whether the venue's tier counts a GNS staking discount is undocumented.

  Raises:
    ApiError: The market opens and closes at different rates.
  """
  ttl = None if refetch else MARKETS_TTL
  row, account, collateral = await asyncio.gather(
    shared.market(symbol, refetch=refetch),
    shared.account(ttl=ttl),
    shared.collateral(ttl=ttl),
  )
  rate = row['fees']['openFeeRate']
  if rate != row['fees']['closeFeeRate']:
    raise ApiError(f'{market_id(symbol)} opens and closes at different fee rates')
  tier = account['feeTierMultiplier']
  if (
    tier is not None
    and not collateral['pairFlags'][row['pairIndex']]['skipFeeTierMultiplier']
  ):
    rate *= tier
  return Fees.symmetric(maker=rate, taker=rate)


async def perp_position(
  shared: Shared, symbol: str, *, ttl: timedelta | None
) -> PerpPosition:
  """The trader's open trades on a market as one position: sizes add up, the entry price
  is weighted by size, and the liquidation price is given only for a single trade.

  With several trades, each is liquidated on its own: no price here means unknown, not
  safe.

  Raises:
    NotImplementedError: Long and short trades are open together, or one has another
      collateral.
  """
  rows = [row for row in await shared.positions(ttl=ttl) if row['market'] == symbol]
  if any(row['collateralSymbol'] != COLLATERAL for row in rows):
    raise NotImplementedError(f'{market_id(symbol)} has a trade not margined in USDC')
  if len({row['side'] for row in rows}) > 1:
    raise NotImplementedError(f'{market_id(symbol)} has long and short trades open')
  if not rows:
    return PerpPosition()
  size = sum((row['size'] for row in rows), Decimal(0))
  return PerpPosition(
    size=signed(rows[0]['side'], size),
    entry_price=sum((r['size'] * r['entryPrice'] for r in rows), Decimal(0)) / size,
    liquidation_price=rows[0]['liquidationPrice'] if len(rows) == 1 else None,
  )


def leverage(shared: Shared, symbol: str) -> Decimal:
  """The leverage set on a market.

  Raises:
    LeverageNotSet: None was set since this client started.
  """
  value = shared.leverages.get(symbol)
  if value is None:
    raise LeverageNotSet(f'Set the leverage of {market_id(symbol)} first')
  return value


async def set_leverage(shared: Shared, symbol: str, leverage: Decimal):
  """Keep the leverage a market opens at.

  Raises:
    ValueError: The market does not take it, or it has more than three decimals.
  """
  row = await shared.market(symbol)
  least, most = row['minLeverage'], row['maxLeverage']
  if not leverage.is_finite() or not least <= leverage <= most:
    raise ValueError(
      f'{market_id(symbol)} takes a leverage from {least} to {most}, not {leverage}'
    )
  if leverage % LEVERAGE_STEP:
    raise ValueError(f'gTrade takes a leverage of three decimals, not {leverage}')
  shared.leverages[symbol] = leverage


async def spendable(shared: Shared, *, ttl: timedelta | None) -> Decimal:
  """The USDC in the wallet that new trades can use: the smaller of its balance and what
  the venue's contract may spend.

  Raises:
    ApiError: The venue answered without USDC.
  """
  for row in (await shared.account(ttl=ttl))['balances']:
    if row['collateral'] == COLLATERAL:
      return min(row['balance'], row['allowance'])
  raise ApiError('gTrade answered without the USDC balance')


async def available_notional(
  shared: Shared, symbol: str, *, ttl: timedelta | None
) -> Decimal:
  """What the wallet's USDC can open, at the leverage set.

  An agent's own limits, such as a daily spend cap, are not included.

  Raises:
    LeverageNotSet: No leverage was set.
    ApiError: The venue answered without USDC.
  """
  multiple = leverage(shared, symbol)
  return await spendable(shared, ttl=ttl) * multiple


async def remaining_position_limit(
  shared: Shared, symbol: str, *, ttl: timedelta | None
) -> RemainingPositionLimit:
  """What the pair's open-interest cap and its group's leave on each side.

  The pair's open interest is what older trades count in USDC, plus what newer ones
  count in the traded asset, at the mark price. The venue's limit on skew is not
  published, so it is not included.

  Raises:
    MissingData: The venue has no mark price now.
  """
  row, collateral, prices = await asyncio.gather(
    shared.market(symbol), shared.collateral(ttl=ttl), shared.prices(ttl=ttl)
  )
  price = prices.get(symbol)
  if price is None:
    id = market_id(symbol)
    raise MissingData(f'gTrade has no mark price for {id}', market_id=id, field='mark')
  interest = collateral['pairOis'][row['pairIndex']]
  cap, tokens = interest['beforeV10'], interest['token']
  long = (cap['max'] - cap['long']) / CAP_SCALE
  short = (cap['max'] - cap['short']) / CAP_SCALE
  long -= tokens['oiLongToken'] / TOKEN_SCALE * price['mark']
  short -= tokens['oiShortToken'] / TOKEN_SCALE * price['mark']
  borrowing = collateral['borrowingFees']['v1']
  # A pair keeps the groups it was in; the last is its current one.
  for membership in borrowing['pairs'][row['pairIndex']]['groups'][-1:]:
    group = borrowing['groups'][membership['groupIndex']]['oi']
    if group['max']:
      long = min(long, (group['max'] - group['long']) / CAP_SCALE)
      short = min(short, (group['max'] - group['short']) / CAP_SCALE)
  return RemainingPositionLimit(
    long=max(long, Decimal(0)), short=max(short, Decimal(0))
  )
