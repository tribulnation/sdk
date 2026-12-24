"""Fees, positions, leverage and the account's cross-margin bucket, read by address."""

from datetime import timedelta
from decimal import Decimal
import asyncio

from typing_extensions import Sequence
from typed_pacifica.account.positions import Position as PositionRow
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.market import Fees, PerpCollateral, PerpPosition
from tribulnation.sdk.util import whole_leverage

from ..core import Shared
from .common import parse_position


def require_cross(positions: Sequence[PositionRow]):
  """Refuse accounts holding an isolated position.

  Raises:
    NotImplementedError: A position is isolated.
  """
  if any(p['isolated'] for p in positions):
    raise NotImplementedError(
      'Pacifica isolated positions are not supported yet: the account totals count '
      'their margin as used, but not in the cross equity'
    )


async def fees(shared: Shared) -> Fees:
  """The account's rates, the same in every market; negative for a rebate."""
  info = await shared.info(ttl=None)
  return Fees.symmetric(maker=info['maker_fee'], taker=info['taker_fee'])


async def perp_position(
  shared: Shared, symbol: str, *, ttl: timedelta | None
) -> PerpPosition:
  """The signed position; no row is flat."""
  for p in await shared.positions(ttl=ttl):
    if p['symbol'] == symbol:
      return parse_position(p)
  return PerpPosition()


async def collateral(shared: Shared, *, ttl: timedelta | None) -> PerpCollateral:
  """The account's one cross bucket, whatever the market.

  Pacifica publishes no account leverage: it is the positions' notional at the mark
  price over the equity.

  Raises:
    NotImplementedError: The account holds an isolated position.
    ApiError: Pacifica sent no cross equity.
  """
  info, positions = await asyncio.gather(
    shared.info(ttl=ttl), shared.positions(ttl=ttl)
  )
  require_cross(positions)
  equity = info['cross_account_equity']
  if equity is None:
    raise ApiError('Pacifica sent no `cross_account_equity` for the account')
  notional = Decimal(0)
  if positions:
    prices = await shared.prices(ttl=ttl)
    notional = sum(
      (p['amount'] * prices[p['symbol']]['mark'] for p in positions), Decimal(0)
    )
  return PerpCollateral(
    equity=equity,
    free_collateral=info['available_to_spend'],
    initial_margin=info['total_margin_used'],
    maintenance_margin=info['cross_mmr'],
    leverage=notional / equity if equity > 0 else Decimal(0),
    margin_mode='cross',
  )


async def leverage(shared: Shared, symbol: str, *, ttl: timedelta | None) -> Decimal:
  """The account's leverage on the market: its setting, else the market's maximum."""
  account = shared.require_account()
  settings = await shared.reads.read(
    ('settings',),
    lambda: shared.call(lambda: shared.client.account.settings(account)),
    ttl=ttl,
  )
  for row in settings['margin_settings']:
    if row['symbol'] == symbol:
      return Decimal(row['leverage'])
  return Decimal((await shared.market(symbol))['max_leverage'])


async def set_leverage(shared: Shared, symbol: str, leverage: Decimal):
  """Set the account's leverage on the market; the next `leverage()` reads it afresh.

  Raises:
    ValueError: `leverage` is not a positive whole number, or is above the market's
      maximum.
    AuthError: The client has no private key.
    BadRequest: Pacifica refused it: it cannot go down while a position is open.
  """
  value = whole_leverage(leverage)
  maximum = (await shared.market(symbol))['max_leverage']
  if value > maximum:
    raise ValueError(
      f'Pacifica {symbol} allows leverage up to {maximum}, got {leverage}'
    )
  await shared.call(
    lambda: shared.client.account.update_leverage(symbol, leverage=value)
  )
  shared.reads.forget(('settings',))
