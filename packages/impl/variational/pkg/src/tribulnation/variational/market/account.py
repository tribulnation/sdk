"""Positions, margin, leverage and fills."""

from collections.abc import AsyncIterable, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
import asyncio

from typed_variational.fills.list import Fill
from typed_variational.schemas import Position as PositionRow
from tribulnation.sdk.core import ApiError, MissingData
from tribulnation.sdk.market import PerpCollateral, PerpPosition, Trade

from ..core import Shared
from .common import signed

PAGE = 500
"""Fills per page, the venue's maximum."""


async def perp_position(
  shared: Shared, symbol: str, *, ttl: timedelta | None
) -> PerpPosition:
  """The signed position; its size is zero when flat."""
  row = await shared.position(symbol, ttl=ttl)
  price = row.get('liquidation_price')
  return PerpPosition(
    size=row['size'],
    entry_price=row.get('entry_price') or Decimal(0),
    liquidation_price=price if price is not None and price > 0 else None,
  )


def notional(row: PositionRow) -> Decimal:
  """The value of a position at the mark price.

  Raises:
    MissingData: The venue has no mark price for it.
  """
  mark = row.get('mark_price')
  if row['size'] == 0:
    return Decimal(0)
  elif mark is None:
    raise MissingData(
      f'Variational has no mark price for {row["symbol"]}',
      market_id=row['symbol'],
      field='mark_price',
    )
  else:
    return abs(row['size']) * mark


async def cross_collateral(shared: Shared, *, ttl: timedelta | None) -> PerpCollateral:
  """The account's cross pool: its collateral not set aside for an isolated market."""
  summary, positions = await asyncio.gather(
    shared.summary(ttl=ttl), shared.positions(ttl=ttl)
  )
  pool = summary['cross']
  value = sum(
    (notional(p) for p in positions if p['margin_mode'] == 'cross'), Decimal(0)
  )
  return PerpCollateral(
    equity=pool['balance'],
    free_collateral=pool['available'],
    initial_margin=pool['initial_margin'],
    maintenance_margin=pool['maintenance_margin'],
    leverage=value / pool['balance'] if pool['balance'] > 0 else Decimal(0),
    margin_mode='cross',
  )


async def collateral(
  shared: Shared, symbol: str, *, ttl: timedelta | None
) -> PerpCollateral:
  """The margin behind one market: the cross pool, or the collateral set aside for it.

  Raises:
    ApiError: The venue names a margin mode the SDK does not know.
  """
  position = await shared.position(symbol, ttl=ttl)
  if position['margin_mode'] == 'cross':
    return await cross_collateral(shared, ttl=ttl)
  elif position['margin_mode'] != 'isolated':
    raise ApiError(f'Unknown Variational margin mode: {position["margin_mode"]!r}')
  summary = await shared.summary(ttl=ttl)
  for bucket in summary['isolated']:
    if bucket['symbol'] == symbol:
      equity = bucket['balance']
      return PerpCollateral(
        equity=equity,
        free_collateral=bucket['available'],
        initial_margin=bucket['initial_margin'],
        maintenance_margin=bucket['maintenance_margin'],
        leverage=notional(position) / equity if equity > 0 else Decimal(0),
        margin_mode='isolated',
      )
  # Nothing set aside yet: a new position draws on the spare cross collateral.
  return PerpCollateral(
    equity=Decimal(0),
    free_collateral=summary['cross']['available'],
    initial_margin=Decimal(0),
    maintenance_margin=Decimal(0),
    leverage=Decimal(0),
    margin_mode='isolated',
  )


async def leverage(shared: Shared, symbol: str, *, ttl: timedelta | None) -> Decimal:
  """The leverage set for the market.

  Raises:
    MissingData: The venue does not know it.
  """
  value = (await shared.position(symbol, ttl=ttl)).get('leverage')
  if value is None:
    raise MissingData(
      f'Variational has no leverage for {symbol}', market_id=symbol, field='leverage'
    )
  return value


def parse_trade(f: Fill) -> Trade:
  """A fill, always as taker: every trade takes the liquidity provider's quote."""
  return Trade(
    id=f['trade_id'],
    order_id=f['order_id'],
    client_order_id=f['client_order_id'],
    price=f['price'],
    qty=signed(f['size'], f['side']),
    time=f['created_at'],
    maker=False,
    details=f,
  )


async def trades_history(
  shared: Shared, symbol: str, start: datetime, end: datetime
) -> AsyncIterable[Sequence[Trade]]:
  """The account's fills with `start <= time <= end`, newest first."""
  pages = shared.client.fills.list_paged(
    symbol=symbol, start=start, end=end, limit=PAGE
  )
  async for page in pages.via(shared.call):
    if page:
      yield [parse_trade(f) for f in page]
