"""The perpetual wallet's cross-margin bucket, and spot wallet balances."""

from collections.abc import Sequence
from decimal import ROUND_DOWN, Decimal, localcontext
from typed_margin_trade.info.spot_clearinghouse_state import SpotClearinghouseState
from typed_margin_trade.schemas import ClearinghouseState
from tribulnation.sdk.market import Balance, PerpCollateral


def spot_balance(state: SpotClearinghouseState, token: int) -> Balance:
  """One spot token's balance, zero when the account holds none; free is what resting
  orders do not hold.

  Args:
    state: The account's `spotClearinghouseState`.
    token: The token index.
  """
  for row in state['balances']:
    if row['token'] == token:
      return Balance(total=row['total'], free=row['total'] - row['hold'])
  return Balance(total=Decimal(0), free=Decimal(0))


def cross_collateral(state: ClearinghouseState) -> PerpCollateral:
  """
  The cross bucket of the perpetual wallet, which is its own account (spot is separate).

  Equity is `crossMarginSummary.accountValue` (unrealized PnL included), initial margin
  its `totalMarginUsed`, maintenance `crossMaintenanceMarginUsed`, free collateral the
  venue's `withdrawable`, and leverage `totalNtlPos / accountValue`.

  Args:
    state: The account's `clearinghouseState`.
  """
  summary = state['crossMarginSummary']
  equity = summary['accountValue']
  return PerpCollateral(
    equity=equity,
    free_collateral=state['withdrawable'],
    initial_margin=summary['totalMarginUsed'],
    maintenance_margin=state['crossMaintenanceMarginUsed'],
    leverage=summary['totalNtlPos'] / equity if equity > 0 else Decimal(0),
    margin_mode='cross',
  )


def order_size_cap(
  max_sizes: Sequence[Decimal],
  *,
  position: Decimal,
  mark: Decimal,
  leverage: Decimal,
) -> Decimal:
  """The free collateral that keeps an order of either side within `maxTradeSzs`.

  An order is at most what closes `position` plus `free * leverage / mark` that opens
  (any other price opens less). So what each side may open is its maximum less what it
  closes, and the smaller of the two sides, times `mark / leverage`, is safe for both: the
  caller's position may have changed side since.
  Never negative: closing needs no margin, so it is not capped.

  Args:
    max_sizes: The largest buy and the largest sell, in base units.
    position: The signed position.
    mark: The mark price the sizes were computed at.
    leverage: The leverage new orders open at.
  """
  buy, sell = max_sizes
  opening = min(buy - max(-position, Decimal(0)), sell - max(position, Decimal(0)))
  with localcontext() as ctx:
    ctx.rounding = ROUND_DOWN
    return max(opening, Decimal(0)) * mark / leverage
