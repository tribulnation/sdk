"""Fees, balances, positions, leverage and the account's cross-margin bucket."""

from datetime import timedelta
from decimal import Decimal
import asyncio

from typing_extensions import Literal, Mapping, Sequence
from typed_backpack.account.get import AccountSummary
from typed_backpack.capital.balances import Balance as WalletBalance
from typed_backpack.capital.collateral import CollateralSummary
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import Balance, Fees, PerpCollateral, PerpPosition

from ..core import Shared
from .common import parse_position

BASIS_POINT = Decimal('0.0001')


async def summary(shared: Shared, *, ttl: timedelta | None) -> AccountSummary:
  """The account's fees and limits."""
  return await shared.reads.read(
    ('account',), lambda: shared.call(shared.client.account.get), ttl=ttl
  )


async def fees(shared: Shared, kind: Literal['SPOT', 'PERP']) -> Fees:
  """The account's rates, the same in every market of a kind; negative for a rebate."""
  info = await summary(shared, ttl=None)
  if kind == 'SPOT':
    maker, taker = info['spotMakerFee'], info['spotTakerFee']
  else:
    maker, taker = info['futuresMakerFee'], info['futuresTakerFee']
  return Fees.symmetric(maker=maker * BASIS_POINT, taker=taker * BASIS_POINT)


async def wallet(
  shared: Shared, *, ttl: timedelta | None
) -> Mapping[str, WalletBalance]:
  """What the account holds of each asset, without what it lends."""
  return await shared.reads.read(
    ('balances',), lambda: shared.call(shared.client.capital.balances), ttl=ttl
  )


def in_wallet(b: WalletBalance) -> Decimal:
  """An asset's whole quantity."""
  return b['available'] + b['locked'] + b['staked']


async def borrow_lend(
  shared: Shared, *, ttl: timedelta | None
) -> Mapping[str, Decimal]:
  """What the account lends of each asset, negative for what it owes."""
  rows = await shared.reads.read(
    ('borrow_lend',), lambda: shared.call(shared.client.borrow_lend.positions), ttl=ttl
  )
  return {p['symbol']: p['netQuantity'] for p in rows}


async def balances(
  shared: Shared, *assets: str, ttl: timedelta | None
) -> Sequence[Balance]:
  """The balance of each asset, zero when the account holds none. What it lends counts in
  `total`, not in `free`; what it owes is not subtracted."""
  held, loans = await asyncio.gather(
    wallet(shared, ttl=ttl), borrow_lend(shared, ttl=ttl)
  )

  def balance(asset: str) -> Balance:
    """One asset's."""
    lent = max(loans.get(asset, Decimal(0)), Decimal(0))
    if (b := held.get(asset)) is None:
      return Balance(total=lent, free=Decimal(0))
    else:
      return Balance(total=in_wallet(b) + lent, free=b['available'])

  return [balance(asset) for asset in assets]


async def margin_balances(
  shared: Shared, *, base: str, quote: str, ttl: timedelta | None
) -> Sequence[Balance]:
  """`balances`, their free amounts at most what orders can take while the account's
  equity also backs positions and debts.

  A buy loses at most its cost in equity. A sale loses less than the asset is worth at
  the mark, as it counts for its worth or less, so with equity in use its free amount is
  what the available equity is worth. Without any in use, a sale needs none.
  """
  (held, cash), info = await asyncio.gather(
    balances(shared, base, quote, ttl=ttl), equity_summary(shared, ttl=ttl)
  )
  available = max(info['netEquityAvailable'], Decimal(0))
  free = held.free
  if info['netEquityLocked'] > 0 or info['borrowLiability'] > 0:
    for c in info['collateral']:
      if c['symbol'] == base and c['collateralWeight'] > 0:
        free = min(free, available / c['assetMarkPrice'])
  return (
    Balance(total=held.total, free=free),
    Balance(total=cash.total, free=min(cash.free, available)),
  )


async def net_balances(shared: Shared) -> dict[str, Decimal]:
  """Everything the account holds or lends less what it owes, by asset."""
  held, loans = await asyncio.gather(
    wallet(shared, ttl=None), borrow_lend(shared, ttl=None)
  )
  totals = {asset: in_wallet(b) for asset, b in held.items()}
  for asset, quantity in loans.items():
    totals[asset] = totals.get(asset, Decimal(0)) + quantity
  return {asset: total for asset, total in totals.items() if total}


async def perp_position(
  shared: Shared, symbol: str, *, ttl: timedelta | None
) -> PerpPosition:
  """The signed position; no row is flat."""
  row = (await shared.positions(ttl=ttl)).get(symbol)
  return PerpPosition() if row is None else parse_position(row)


async def equity_summary(shared: Shared, *, ttl: timedelta | None) -> CollateralSummary:
  """The account's equity, what of it is in use, and the assets that make it up."""
  return await shared.reads.read(
    ('collateral',), lambda: shared.call(shared.client.capital.collateral), ttl=ttl
  )


async def collateral(shared: Shared, *, ttl: timedelta | None) -> PerpCollateral:
  """The account's one cross bucket, whatever the market, in USDC.

  Backpack gives the maintenance margin as a fraction of the account's total exposure,
  borrows included, which its margin fraction is equity over.

  Raises:
    MissingData: Backpack sent no margin fraction for an account with exposure.
  """
  info, positions = await asyncio.gather(
    equity_summary(shared, ttl=ttl),
    shared.positions(ttl=ttl),
  )
  equity, fraction = info['netEquity'], info.get('marginFraction')
  if fraction:
    maintenance = info['mmf'] * equity / fraction
  elif info['netExposureFutures'] or info['borrowLiability']:
    raise MissingData(
      'Backpack sent no margin fraction', market_id='perp', field='marginFraction'
    )
  else:
    maintenance = Decimal(0)
  notional = sum(
    (abs(p['netQuantity']) * p['markPrice'] for p in positions.values()), Decimal(0)
  )
  return PerpCollateral(
    equity=equity,
    free_collateral=info['netEquityAvailable'],
    initial_margin=info['netEquityLocked'],
    maintenance_margin=maintenance,
    leverage=notional / equity if equity > 0 else Decimal(0),
    margin_mode='cross',
  )


async def leverage(shared: Shared, symbol: str, *, ttl: timedelta | None) -> Decimal:
  """The account's leverage limit, or the market's highest leverage where lower.

  Raises:
    MissingData: Backpack sent no initial margin for the market.
  """
  market, info = await asyncio.gather(
    shared.market(symbol, 'PERP'), summary(shared, ttl=ttl)
  )
  margin = market.get('imfFunction')
  if margin is None:
    raise MissingData(
      'Backpack sent no initial margin for the market',
      market_id=symbol,
      field='imfFunction',
    )
  return min(info['leverageLimit'], 1 / margin['base'])
