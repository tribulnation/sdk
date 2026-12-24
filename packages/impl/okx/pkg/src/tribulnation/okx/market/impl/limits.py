"""How much more position OKX lets the account open. No I/O."""

from decimal import Decimal

from typing_extensions import Sequence
from typed_okx.account.instruments import AccountInstrument
from typed_okx.account.positions import Position
from typed_okx.public.position_tiers import PositionTier
from typed_okx.trade.schemas import Order
from tribulnation.sdk.market import RemainingPositionLimit

from tribulnation.okx.core import number
from .account import ZERO, contracts


def leverage_in_use(rows: Sequence[Position], row: AccountInstrument) -> Decimal | None:
  """The leverage that sets the tier: that of the open cross position, or without one the
  instrument's maximum, which leaves the least room."""
  open_at = [
    lever
    for p in rows
    if p['instId'] == row['instId'] and p['mgnMode'] == 'cross' and p['pos'] != 0
    if (lever := number(p.get('lever', ''))) is not None
  ]
  return max(open_at, default=number(row['lever']))


def tier_size(tiers: Sequence[PositionTier], leverage: Decimal) -> Decimal | None:
  """The largest position, in contracts, that the tiers allow at a leverage; `None`
  without tiers."""
  bounds = [
    (lever, size)
    for tier in tiers
    if (lever := number(tier['maxLever'])) is not None
    and (size := number(tier['maxSz'])) is not None
  ]
  if bounds:
    return max((size for lever, size in bounds if lever >= leverage), default=ZERO)


def remaining_position_limit(
  row: AccountInstrument,
  *,
  family: frozenset[str],
  positions: Sequence[Position],
  orders: Sequence[Order],
  tiers: Sequence[PositionTier],
  value: Decimal,
) -> RemainingPositionLimit:
  """What is left per direction: the smaller of OKX's own remainder and of the leverage
  tier, less the positions and open orders of the family in that direction.

  Args:
    row: The account's instrument.
    family: The instruments whose contracts count together.
    positions: The account's positions.
    orders: The account's open orders.
    tiers: The family's tiers in cross margin.
    value: What one contract is worth at the mark, in quote units.
  """
  leverage = leverage_in_use(positions, row)
  largest = None if leverage is None else tier_size(tiers, leverage)
  held = [contracts(p) for p in positions if p['instId'] in family]

  def room(quota: Decimal | None, used: Decimal) -> Decimal | None:
    """What is left in one direction, with `used` contracts taken."""
    tier = None if largest is None else (largest - used) * value
    if bounds := [bound for bound in (quota, tier) if bound is not None]:
      return max(min(bounds), ZERO)

  def resting(side: str) -> Decimal:
    """The contracts of the open orders on one side."""
    return sum(
      (
        o['sz'] - o['accFillSz']
        for o in orders
        if o['instId'] in family and o['side'] == side
      ),
      ZERO,
    )

  return RemainingPositionLimit(
    long=room(
      number(row['longPosRemainingQuota']),
      sum((size for size in held if size > 0), ZERO) + resting('buy'),
    ),
    short=room(
      number(row['shortPosRemainingQuota']),
      sum((-size for size in held if size < 0), ZERO) + resting('sell'),
    ),
  )
