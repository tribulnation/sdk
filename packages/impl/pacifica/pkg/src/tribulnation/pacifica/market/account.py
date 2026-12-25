"""Fees, spot balances, positions, leverage and the account's cross-margin bucket, read by
address."""

from datetime import timedelta
from decimal import Decimal
import asyncio

from typing_extensions import Mapping, Sequence
from typed_pacifica.account.info import AccountInfo
from typed_pacifica.account.positions import Position as PositionRow
from typed_pacifica.orders.open import OpenOrder
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.market import Balance, Fees, PerpCollateral, PerpPosition
from tribulnation.sdk.util import whole_leverage

from ..core import COLLATERAL, Shared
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


def parse_balance(
  info: AccountInfo,
  orders: Sequence[OpenOrder],
  spot: Mapping[str, str],
  asset: str,
) -> Balance:
  """One asset's balance, zero when the account holds none. Pacifica names no free amount:
  it is the total less what the resting spot orders hold, a buy its value in USDC and a
  sell its size.

  USDC also backs the perpetuals, so its free amount is at most what Pacifica lets the
  account spend. That can be more than the USDC held, as a loan against spot assets.

  Args:
    info: The account.
    orders: Its resting limit orders, in every market.
    spot: The base asset of every spot market, by symbol.
    asset: `USDC`, or a spot asset.
  """
  held = Decimal(0)
  for o in orders:
    if (base := spot.get(o['symbol'])) is not None:
      left = o['initial_amount'] - o['filled_amount'] - o['cancelled_amount']
      if asset == COLLATERAL and o['side'] == 'bid':
        held += left * o['price']
      elif asset == base and o['side'] == 'ask':
        held += left
  if asset == COLLATERAL:
    total = info['balance']
    free = min(total - held, info['available_to_spend'])
  else:
    amounts = {b['symbol']: b['amount'] for b in info['spot_balances']}
    total = amounts.get(asset, Decimal(0))
    free = total - held
  return Balance(total=total, free=max(free, Decimal(0)))


async def balances(
  shared: Shared, *assets: str, ttl: timedelta | None
) -> Sequence[Balance]:
  """The balance of each asset, from one read of the account and one of its orders."""
  info, orders, spot = await asyncio.gather(
    shared.info(ttl=ttl), shared.open_orders(ttl=ttl), shared.spot_assets()
  )
  return [parse_balance(info, orders, spot, asset) for asset in assets]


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
  return Decimal((await shared.market(symbol, 'perpetual'))['max_leverage'])


async def set_leverage(shared: Shared, symbol: str, leverage: Decimal):
  """Set the account's leverage on the market; the next `leverage()` reads it afresh.

  Raises:
    ValueError: `leverage` is not a positive whole number, or is above the market's
      maximum.
    AuthError: The client has no private key.
    BadRequest: Pacifica refused it: it cannot go down while a position is open.
  """
  value = whole_leverage(leverage)
  maximum = (await shared.market(symbol, 'perpetual'))['max_leverage']
  if value > maximum:
    raise ValueError(
      f'Pacifica {symbol} allows leverage up to {maximum}, got {leverage}'
    )
  await shared.call(
    lambda: shared.client.account.update_leverage(symbol, leverage=value)
  )
  shared.reads.forget(('settings',))
