"""Positions, margin, leverage and fills."""

from collections.abc import AsyncIterable, Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import asyncio

from typing_extensions import Literal
from typed_variational.account.summary import (
  AccountSummary,
  CrossMargin,
  IsolatedMargin,
)
from typed_variational.fills.list import Fill
from typed_variational.schemas import Position as PositionRow
from tribulnation.sdk.core import ApiError, MissingData
from tribulnation.sdk.market import PerpCollateral, PerpPosition, Trade

from ..core import Shared
from .common import signed

PAGE = 500
"""Fills per page, the venue's maximum."""
FILLS_WINDOW = timedelta(days=7)
"""The longest time one request for a market's fills may cover."""


async def perp_position(
  shared: Shared, symbol: str, *, ttl: timedelta | None
) -> PerpPosition:
  """The signed position; its size is zero when flat. One read has every market."""
  for row in await shared.positions(ttl=ttl):
    if row['symbol'] == symbol:
      price = row.get('liquidation_price')
      return PerpPosition(
        size=row['size'],
        entry_price=row.get('entry_price') or Decimal(0),
        liquidation_price=price if price is not None and price > 0 else None,
      )
  return PerpPosition(size=Decimal(0), entry_price=Decimal(0), liquidation_price=None)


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


def margin(
  pool: CrossMargin | IsolatedMargin,
  *,
  value: Decimal,
  mode: Literal['cross', 'isolated'],
) -> PerpCollateral:
  """The collateral behind positions worth `value`."""
  equity = pool['balance']
  return PerpCollateral(
    equity=equity,
    free_collateral=pool['available'],
    initial_margin=pool['initial_margin'],
    maintenance_margin=pool['maintenance_margin'],
    leverage=value / equity if equity > 0 else Decimal(0),
    margin_mode=mode,
  )


def cross_margin(
  summary: AccountSummary, positions: Sequence[PositionRow]
) -> PerpCollateral:
  """The account's cross pool: its collateral not set aside for an isolated market."""
  value = sum(
    (notional(p) for p in positions if p['margin_mode'] == 'cross'), Decimal(0)
  )
  return margin(summary['cross'], value=value, mode='cross')


def isolated_pool(
  summary: AccountSummary, position: PositionRow
) -> IsolatedMargin | None:
  """What is set aside for a market; `None` in cross margin, or when nothing is yet.

  Raises:
    ApiError: The venue names a margin mode the SDK does not know.
  """
  if position['margin_mode'] not in ('cross', 'isolated'):
    raise ApiError(f'Unknown Variational margin mode: {position["margin_mode"]!r}')
  if position['margin_mode'] == 'isolated':
    for pool in summary['isolated']:
      if pool['symbol'] == position['symbol']:
        return pool


async def cross_collateral(shared: Shared, *, ttl: timedelta | None) -> PerpCollateral:
  """The account's cross pool."""
  return cross_margin(
    *await asyncio.gather(shared.summary(ttl=ttl), shared.positions(ttl=ttl))
  )


async def collateral(
  shared: Shared, symbol: str, *, ttl: timedelta | None
) -> PerpCollateral:
  """The margin behind one market: the cross pool, or the collateral set aside for it.

  Raises:
    ApiError: The venue names a margin mode the SDK does not know.
  """
  summary, positions = await asyncio.gather(
    shared.summary(ttl=ttl), shared.positions(ttl=ttl)
  )
  position = next((p for p in positions if p['symbol'] == symbol), None)
  if position is None:  # Flat: only this read has the margin mode.
    position = await shared.position(symbol, ttl=ttl)
  pool = isolated_pool(summary, position)
  if pool is not None:
    return margin(pool, value=notional(position), mode='isolated')
  elif position['margin_mode'] == 'cross':
    return cross_margin(summary, positions)
  # Nothing set aside yet: a new position draws on the spare cross collateral.
  return PerpCollateral(
    equity=Decimal(0),
    free_collateral=summary['cross']['available'],
    initial_margin=Decimal(0),
    maintenance_margin=Decimal(0),
    leverage=Decimal(0),
    margin_mode='isolated',
  )


async def available_notional(
  shared: Shared, symbol: str, *, ttl: timedelta | None
) -> Decimal:
  """The market's leverage times the collateral free for it, in two requests.

  Raises:
    MissingData: The venue does not know the leverage.
  """
  summary, position = await asyncio.gather(
    shared.summary(ttl=ttl), shared.position(symbol, ttl=ttl)
  )
  pool = isolated_pool(summary, position) or summary['cross']
  return pool['available'] * leverage(position)


def leverage(position: PositionRow) -> Decimal:
  """The leverage set for the position's market.

  Raises:
    MissingData: The venue does not know it.
  """
  value = position.get('leverage')
  if value is None:
    raise MissingData(
      f'Variational has no leverage for {position["symbol"]}',
      market_id=position['symbol'],
      field='leverage',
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
  shared: Shared, symbol: str, *, start: datetime, end: datetime
) -> AsyncIterable[Sequence[Trade]]:
  """The account's fills with `start <= time <= end`, newest first."""
  # In UTC: in a zone with summer time, a week can last 169 hours.
  start = start.astimezone(timezone.utc)
  end = min(end.astimezone(timezone.utc), datetime.now(timezone.utc))
  while start <= end:
    lower = max(start, end - FILLS_WINDOW)
    pages = shared.client.fills.list_paged(
      symbol=symbol, start=lower, end=end, limit=PAGE
    )
    async for page in pages.via(shared.call):
      if page:
        yield [parse_trade(f) for f in page]
    end = lower - timedelta(milliseconds=1)
