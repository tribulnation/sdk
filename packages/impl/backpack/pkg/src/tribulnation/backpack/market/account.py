"""Fees, balances, positions, leverage and the account's cross-margin bucket."""

from datetime import timedelta
from decimal import Decimal
import asyncio

from typing_extensions import Literal, Sequence
from typed_backpack.account.get import AccountSummary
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


async def balances(
  shared: Shared, *assets: str, ttl: timedelta | None
) -> Sequence[Balance]:
  """The balance of each asset, from one read; zero when the account holds none. Lent
  assets are not in it."""
  rows = await shared.reads.read(
    ('balances',), lambda: shared.call(shared.client.capital.balances), ttl=ttl
  )
  empty = Balance(total=Decimal(0), free=Decimal(0))
  return [
    Balance(total=b['available'] + b['locked'] + b['staked'], free=b['available'])
    if (b := rows.get(asset)) is not None
    else empty
    for asset in assets
  ]


async def perp_position(
  shared: Shared, symbol: str, *, ttl: timedelta | None
) -> PerpPosition:
  """The signed position; no row is flat."""
  row = (await shared.positions(ttl=ttl)).get(symbol)
  return PerpPosition() if row is None else parse_position(row)


async def collateral(shared: Shared, *, ttl: timedelta | None) -> PerpCollateral:
  """The account's one cross bucket, whatever the market, in USDC.

  Backpack gives the maintenance margin as a fraction of the futures exposure.
  """
  info, positions = await asyncio.gather(
    shared.reads.read(
      ('collateral',), lambda: shared.call(shared.client.capital.collateral), ttl=ttl
    ),
    shared.positions(ttl=ttl),
  )
  equity = info['netEquity']
  notional = sum(
    (abs(p['netQuantity']) * p['markPrice'] for p in positions.values()), Decimal(0)
  )
  return PerpCollateral(
    equity=equity,
    free_collateral=info['netEquityAvailable'],
    initial_margin=info['netEquityLocked'],
    maintenance_margin=info['mmf'] * info['netExposureFutures'],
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
