"""Positions, leverage, position limits and the account's cross-margin bucket.

Every read here works with an API key alone, and is shared between markets and
concurrent callers for their `ttl`.
"""

from datetime import timedelta
from decimal import Decimal
import asyncio
import logging

from typing_extensions import Sequence
from typed_evedex.exchange.account.available_balance import AvailableBalance
from typed_evedex.exchange.market.instruments import InstrumentInfo
from typed_evedex.schemas import Instrument, Position, User
from tribulnation.sdk.market import PerpCollateral, PerpPosition, RemainingPositionLimit
from tribulnation.sdk.util import whole_leverage

from ..core import DEFAULT_LEVERAGE, Shared
from .common import signed

log = logging.getLogger(__name__)

OVERRIDE_UNOBSERVED = (
  'EVEDEX per-account leverage limits (`riskFactorOverride.leverageLimit`) are not '
  'supported yet: which instruments they apply to is undocumented'
)

ANY_AGE = timedelta.max
"""The `ttl` of the leverage an order signs on an instrument with no target (see
`order_leverage`): any stored positions answer will do, so an order costs no read once
one is stored. The setting changes through `set_leverage`, which drops the stored
answer, or by hand on the venue; a refused order drops it too (`orders.place_order`), so
the next one reads the setting afresh."""


async def positions(shared: Shared, *, ttl: timedelta | None) -> Sequence[Position]:
  """Every position record of the account (`positions.list`), flat ones included: a
  record keeps an instrument's leverage setting at zero quantity."""
  shared.require_account()
  result = await shared.reads.read(
    ('positions',),
    lambda: shared.call(shared.client.exchange.positions.list),
    ttl=ttl,
  )
  return result['list']


def record(rows: Sequence[Position], instrument: str) -> Position | None:
  """The account's position record on an instrument, if it has one."""
  for p in rows:
    if p['instrument'] == instrument:
      return p


async def perp_position(
  shared: Shared, instrument: str, *, ttl: timedelta | None
) -> PerpPosition:
  """The signed position and entry price; `quantity` is unsigned beside `side`. The
  venue publishes a bankruptcy price, not a liquidation price, so none is reported."""
  p = record(await positions(shared, ttl=ttl), instrument)
  if p is None or p['quantity'] == 0:
    return PerpPosition()
  return PerpPosition(size=signed(p['side'], p['quantity']), entry_price=p['avgPrice'])


def setting(shared: Shared, p: Position | None, instrument: str) -> int:
  """The instrument's leverage given its position record `p`: the record's, which keeps
  the setting while flat; without one, the target `set_leverage` stored (what the next
  order signs), else the venue's default of 1 for an instrument never set."""
  if p is not None:
    return p['leverage']
  else:
    return shared.leverage_targets.get(instrument, DEFAULT_LEVERAGE)


async def leverage(shared: Shared, instrument: str, *, ttl: timedelta | None) -> int:
  """The account's leverage on the instrument (`setting`). A position record reports
  the venue's setting even where it differs from the target orders sign (a leverage
  changed from another client): this reads the venue, `order_leverage` is what orders
  sign."""
  p = record(await positions(shared, ttl=ttl), instrument)
  return setting(shared, p, instrument)


async def order_leverage(shared: Shared, row: InstrumentInfo) -> int:
  """The leverage an order on the instrument signs.

  Every order carries one, which a position the order opens takes as far as seen (on
  mainnet, 2026-11-28, legs set to 5x were at 1x after going flat or flipping), so
  signing anything but the setting wanted may change it. The target `set_leverage`
  stored, when there is one, costs no read and outlives a stale or missing position
  record. A target above the instrument's cached `maxLeverage` (the venue lowered it)
  is dropped with a warning rather than signed into orders the venue refuses. Without
  a target, the setting from any stored positions answer (`ANY_AGE`), the venue's
  default of 1 where the instrument has no record.
  """
  name = row['name']
  target = shared.leverage_targets.get(name)
  if target is not None and target > row['maxLeverage']:
    log.warning(
      'EVEDEX %s: leverage target %s is above the maximum %s; dropped, orders sign '
      'the venue setting until set_leverage is called again',
      name,
      target,
      row['maxLeverage'],
    )
    drop_target(shared, name)
    target = None
  if target is not None:
    return target
  else:
    return await leverage(shared, name, ttl=ANY_AGE)


def drop_target(shared: Shared, name: str):
  """Forget the instrument's leverage target, so orders sign the venue setting again."""
  shared.leverage_targets.pop(name, None)


async def set_leverage(shared: Shared, name: str, value: Decimal):
  """Set the account's leverage on the instrument (`positions.set_leverage`), checked
  against the instrument's `maxLeverage` first. Not signed: an API key suffices. The
  shared positions read is dropped, so the next `leverage()` reads the new setting, and
  the value becomes the instrument's target: every later order signs it
  (`order_leverage`), so no order of this client replaces the setting. A different
  target already set here is replaced with a warning (two tasks disagreeing).

  Raises:
    ValueError: `value` is not a positive whole number, or is above the instrument's
      maximum.
    AuthError: The client is public.
  """
  row = await shared.instrument(name)
  whole = whole_leverage(value)
  if whole > row['maxLeverage']:
    raise ValueError(
      f'EVEDEX {name} allows leverage up to {row["maxLeverage"]}, got {value}'
    )
  shared.require_account()
  await shared.call(
    lambda: shared.client.exchange.positions.set_leverage(name, leverage=whole)
  )
  previous = shared.leverage_targets.get(name)
  if previous is not None and previous != whole:
    log.warning(
      'EVEDEX %s: leverage target %s replaced by %s; every later order of this '
      'client signs %s',
      name,
      previous,
      whole,
      whole,
    )
  shared.leverage_targets[name] = whole
  shared.reads.forget(('positions',))


async def available_balance(
  shared: Shared, *, ttl: timedelta | None
) -> AvailableBalance:
  """The account's margin summary, shared for the caller's `ttl`."""
  shared.require_account()
  return await shared.reads.read(
    ('available_balance',),
    lambda: shared.call(shared.client.exchange.account.available_balance),
    ttl=ttl,
  )


def bucket(summary: AvailableBalance, rows: Sequence[Position]) -> PerpCollateral:
  """The account's one cross bucket.

  Equity is the trading balance (`funding.balance`) plus every position's
  `unRealizedPnL`; free collateral is the venue's `availableBalance` (the balance less
  the initial margin of positions and open orders and less negative unrealized PnL);
  the initial margin is the positions' (open orders' reservations show in free
  collateral only); the maintenance margin the positions' `maintenanceMargin`; and
  leverage the positions' `volume` (notional) over equity.
  """
  equity = summary['funding']['balance'] + sum(
    (p['unRealizedPnL'] for p in rows), Decimal(0)
  )
  notional = sum((p['volume'] for p in summary['position']), Decimal(0))
  return PerpCollateral(
    equity=equity,
    free_collateral=summary['availableBalance'],
    initial_margin=sum((p['initialMargin'] for p in summary['position']), Decimal(0)),
    maintenance_margin=sum((p['maintenanceMargin'] for p in rows), Decimal(0)),
    leverage=notional / equity if notional and equity > 0 else Decimal(0),
    margin_mode='cross',
  )


async def collateral(shared: Shared, *, ttl: timedelta | None) -> PerpCollateral:
  """The account's one cross bucket, whatever the market."""
  summary, rows = await asyncio.gather(
    available_balance(shared, ttl=ttl), positions(shared, ttl=ttl)
  )
  return bucket(summary, rows)


async def me(shared: Shared, *, ttl: timedelta | None) -> User:
  """The account's user record (fee rates, risk overrides), shared for `ttl`."""
  shared.require_account()
  return await shared.reads.read(
    ('me',), lambda: shared.call(shared.client.exchange.account.me), ttl=ttl
  )


def remaining_position_limit(
  instrument: Instrument, *, user: User, size: Decimal, leverage: int
) -> RemainingPositionLimit:
  """The room per direction under the instrument's `leverageLimit` tier for the
  account's leverage, as notional at the mark price.

  `leverageLimit` maps a leverage to the largest position notional allowed at it; a
  leverage the table does not name has no published limit (`None`). The venue
  publishes no open-interest cap.

  Raises:
    NotImplementedError: The account has its own leverage limits.
  """
  if 'leverageLimit' in user['riskFactorOverride']:
    raise NotImplementedError(OVERRIDE_UNOBSERVED)
  mark = instrument['markPrice']
  return RemainingPositionLimit.capped(
    max_notional=instrument['leverageLimit'].get(str(leverage)),
    position=size * mark,
  )
