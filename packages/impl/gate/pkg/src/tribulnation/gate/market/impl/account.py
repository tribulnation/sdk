"""The account in SDK terms: its modes, balances, positions, collateral and limits. No I/O."""

from decimal import Decimal

from typing_extensions import Literal, Mapping, Sequence
from typed_gate.futures.fee import FuturesFee
from typed_gate.futures.risk_limit_table import FuturesRiskLimitTier
from typed_gate.futures.risk_limit_tiers import FuturesLimitRiskTiers
from typed_gate.futures.schemas import (
  Contract,
  FuturesAccount,
  FuturesOrder,
  Position,
)
from typed_gate.spot.accounts import SpotAccount
from typed_gate.spot.batch_fee import SpotFee
from typed_gate.account.unified.mode import UnifiedModeSet
from tribulnation.sdk.core import ApiError, MissingData, NotSupported
from tribulnation.sdk.market import (
  Balance,
  Collateral,
  Fees,
  PerpCollateral,
  PerpPosition,
  RemainingPositionLimit,
)

from tribulnation.gate.core import present

ZERO = Decimal(0)
FUTURES = 'the futures account'
"""How errors name the account, which has no market ID."""
LIQUIDATION_FEE = Decimal('0.00075')
"""What Gate's margin holds of a value for a liquidation's fee, on top of `1 / leverage`."""
MARGIN_MODES: Mapping[int, str] = {
  1: 'multi-currency margin',
  2: 'portfolio margin',
  3: 'single-currency margin',
}
"""The modes of a unified account, by the futures account's `margin_mode`."""


def check_spot(mode: UnifiedModeSet):
  """Refuse a unified account, whose spot balances include loans.

  Raises:
    NotImplementedError: The account is unified.
    MissingData: Gate does not send the mode.
  """
  name = present(mode.get('mode'), 'the account', 'mode')
  if name != 'classic':
    raise NotImplementedError(
      f'Gate spot balances are not supported in the unified account mode {name}; use a '
      'classic account'
    )


def check_perp(account: FuturesAccount):
  """Refuse the accounts where orders and margin mean something else.

  Raises:
    NotImplementedError: The account is unified, or keeps long and short positions apart.
    MissingData: Gate does not send the modes.
  """
  margin_mode = present(account.get('margin_mode'), FUTURES, 'margin_mode')
  if margin_mode != 0 or account.get('enable_credit'):
    name = MARGIN_MODES.get(margin_mode, 'unified')
    raise NotImplementedError(
      f'Gate perpetuals are not supported in the account mode {name} (margin_mode '
      f'{margin_mode}); use a classic account'
    )
  position_mode = present(account.get('position_mode'), FUTURES, 'position_mode')
  if position_mode != 'single':
    raise NotImplementedError(
      f'Gate perpetuals are not supported in the position mode {position_mode}: an order '
      'does not say whether it opens or closes; use one-way mode (single)'
    )


def balance(rows: Sequence[SpotAccount], asset: str) -> Balance:
  """One currency's balance, zero without a row.

  Raises:
    MissingData: Gate leaves out an amount.
  """
  for row in rows:
    if row.get('currency') == asset:
      free = present(row.get('available'), asset, 'available')
      return Balance(
        total=free + present(row.get('locked'), asset, 'locked'), free=free
      )
  return Balance(total=ZERO, free=ZERO)


def held(rows: Sequence[Position], contract: str) -> Sequence[tuple[Position, Decimal]]:
  """A contract's open positions with their contracts, negative when short.

  Raises:
    MissingData: Gate sends no size.
  """
  sizes: list[tuple[Position, Decimal]] = []
  for row in rows:
    if row.get('contract') == contract:
      size = present(row.get('size'), contract, 'size')
      if (mode := row.get('mode')) in ('dual_long', 'dual_short'):
        size = abs(size) if mode == 'dual_long' else -abs(size)
      if size != 0:
        sizes.append((row, size))
  return sizes


def position(rows: Sequence[Position], contract: str, size: Decimal) -> PerpPosition:
  """A contract's position, long and short added up.

  Several rows have no liquidation price in common; their entry price is the average of
  the side that is left.

  Args:
    size: Base units per contract.

  Raises:
    MissingData: Gate sends no size or no entry price.
  """
  open = held(rows, contract)
  net = sum((contracts for _, contracts in open), ZERO)
  if net == 0:
    return PerpPosition()
  side = [(row, contracts) for row, contracts in open if contracts * net > 0]
  cost = sum(
    (
      contracts * present(row.get('entry_price'), contract, 'entry_price')
      for row, contracts in side
    ),
    ZERO,
  )
  return PerpPosition(
    size=net * size,
    entry_price=cost / sum((contracts for _, contracts in side), ZERO),
    liquidation_price=open[0][0].get('liq_price') or None if len(open) == 1 else None,
  )


def margin_mode(row: Position | None, contract: str) -> Literal['cross', 'isolated']:
  """The margin mode of a contract: cross before it is ever used.

  Raises:
    MissingData: Gate does not send it.
    ApiError: It is another one.
  """
  mode = 'cross' if row is None else row.get('pos_margin_mode')
  match present(mode, contract, 'pos_margin_mode'):
    case 'cross':
      return 'cross'
    case 'isolated':
      return 'isolated'
    case other:
      raise ApiError(f'Gate has an unknown margin mode for {contract}: {other}')


def lever(row: Position, contract: str) -> Decimal:
  """The leverage of a contract.

  Raises:
    MissingData: Gate leaves it out, or sends 0.
  """
  return present(row.get('lever') or None, contract, 'lever')


def ratio(notional: Decimal, equity: Decimal) -> Decimal:
  """Leverage in use: 0 when flat, infinite without equity."""
  if notional == 0:
    return ZERO
  else:
    return notional / equity if equity > 0 else Decimal('Infinity')


def cross_collateral(
  account: FuturesAccount | None, rows: Sequence[Position]
) -> PerpCollateral:
  """The pool of the cross positions: zero without a futures account.

  Raises:
    MissingData: Gate leaves out a figure.
  """
  if account is None:
    equity = free = initial = maintenance = ZERO
  else:
    equity = present(
      account.get('cross_margin_balance'), FUTURES, 'cross_margin_balance'
    )
    free = present(account.get('cross_available'), FUTURES, 'cross_available')
    initial = present(
      account.get('cross_initial_margin'), FUTURES, 'cross_initial_margin'
    )
    maintenance = present(
      account.get('cross_maintenance_margin'), FUTURES, 'cross_maintenance_margin'
    )
  notional = ZERO
  for row in rows:
    contract = row.get('contract', FUTURES)
    if present(row.get('size'), contract, 'size') != 0:
      if margin_mode(row, contract) == 'cross':
        notional += abs(present(row.get('value'), contract, 'value'))
  return PerpCollateral(
    equity=equity,
    free_collateral=max(free, ZERO),
    initial_margin=initial,
    maintenance_margin=maintenance,
    leverage=ratio(notional, equity),
    margin_mode='cross',
  )


def isolated_collateral(row: Position, contract: str) -> PerpCollateral:
  """An isolated position's own bucket.

  Raises:
    MissingData: Gate leaves out a figure.
  """
  equity = present(row.get('margin'), contract, 'margin') + present(
    row.get('unrealised_pnl'), contract, 'unrealised_pnl'
  )
  initial = present(row.get('initial_margin'), contract, 'initial_margin')
  maintenance = present(row.get('maintenance_margin'), contract, 'maintenance_margin')
  notional = abs(present(row.get('value'), contract, 'value'))
  return PerpCollateral(
    equity=equity,
    free_collateral=max(equity - initial, ZERO),
    initial_margin=initial,
    maintenance_margin=maintenance,
    leverage=ratio(notional, equity),
    margin_mode='isolated',
  )


def fees(rates: Mapping[str, SpotFee] | Mapping[str, FuturesFee], id: str) -> Fees:
  """The account's rates on one market, a rebate negative as in the SDK.

  Raises:
    MissingData: Gate does not send both rates.
  """
  row = present(rates.get(id), id, 'fee')
  return Fees.symmetric(
    maker=present(row.get('maker_fee'), id, 'maker_fee'),
    taker=present(row.get('taker_fee'), id, 'taker_fee'),
  )


def remaining_position_limit(
  tiers: Sequence[FuturesRiskLimitTier] | Sequence[FuturesLimitRiskTiers],
  *,
  leverage: Decimal,
  contract: str,
  positions: Sequence[Position],
  orders: Sequence[FuturesOrder],
  value: Decimal,
) -> RemainingPositionLimit:
  """What is left per direction of the largest risk limit that the leverage allows, less the
  position and the open orders in that direction.

  Args:
    positions: The account's positions.
    orders: The account's open orders.
    value: What one contract is worth at the mark, in quote units.

  Raises:
    MissingData: Gate sends no tiers, or leaves out a size.
  """
  if not tiers:
    raise MissingData(
      f'Gate sends no risk limits for {contract}', market_id=contract, field='tiers'
    )
  largest = max(
    (tier['risk_limit'] for tier in tiers if tier['leverage_max'] >= leverage),
    default=ZERO,
  )
  net = sum((contracts for _, contracts in held(positions, contract)), ZERO)
  bought = max(net, ZERO) + resting(orders, contract, 1)
  sold = max(-net, ZERO) + resting(orders, contract, -1)
  return RemainingPositionLimit(
    long=max(largest - bought * value, ZERO), short=max(largest - sold * value, ZERO)
  )


def resting(
  orders: Sequence[FuturesOrder], contract: str, side: Decimal | int
) -> Decimal:
  """How many contracts the open orders of one side still have to fill.

  Args:
    side: Positive for the buys, negative for the sells.

  Raises:
    MissingData: Gate leaves out a size.
  """
  return sum(
    (
      abs(present(order.get('left'), contract, 'left'))
      for order in orders
      if order.get('contract') == contract
      and present(order.get('size'), contract, 'size') * side > 0
    ),
    ZERO,
  )


def margin_funding(
  account: FuturesAccount,
  row: Position,
  *,
  contract: Contract,
  positions: Sequence[Position],
  orders: Sequence[FuturesOrder],
) -> Collateral:
  """What the cross pool has for new orders on a contract, never more than Gate allows.

  Gate does not say whether `cross_available` counts open orders, nor whether
  `cross_margin_balance` has the unrealized profit or loss. Its profits cannot be used as
  margin for other positions. So this is the lowest of what is available and of the balance
  less the margins and the larger of the profits and the losses: a profit does not make up
  for another position's loss. It leaves room for the liquidation fee, which Gate's margin
  includes.

  Args:
    row: The contract's position and leverage.
    positions: The account's positions.
    orders: The account's open orders.

  Raises:
    NotSupported: The contract is in isolated margin, the account has trial funds that the
      contract does not take, or the orders that close the position are larger than it.
    MissingData: Gate leaves out a figure.

  References:
    - [Initial margin](https://www.gate.com/help/futures/perpetual/22148/calculation-of-initial-margin)
    - [Unrealized profit](https://www.gate.com/help/futures/perpetual/16697)
  """
  name = contract['name']
  if margin_mode(row, name) == 'isolated':
    raise NotSupported(
      f'Gate margin snapshots are not supported in isolated margin: {name}'
    )
  if present(account.get('bonus'), FUTURES, 'bonus') and not contract['enable_bonus']:
    raise NotSupported(
      f'Gate margin snapshots are not supported with trial funds, which {name} does not '
      'take: Gate does not say whether they count as available'
    )
  net = sum((contracts for _, contracts in held(positions, name)), ZERO)
  if net != 0 and resting(orders, name, -net) > abs(net):
    raise NotSupported(
      f'Gate margin snapshots are not supported on {name} while the open orders that '
      'close the position are larger than it: they also hold margin'
    )

  def figure(
    field: Literal[
      'available',
      'cross_available',
      'cross_margin_balance',
      'cross_unrealised_pnl',
      'cross_initial_margin',
      'cross_order_margin',
    ],
  ) -> Decimal:
    """One of the account's figures."""
    return present(account.get(field), FUTURES, field)

  results = [
    present(position.get('unrealised_pnl'), FUTURES, 'unrealised_pnl')
    for position in positions
    if present(position.get('size'), FUTURES, 'size') != 0
    and margin_mode(position, FUTURES) == 'cross'
  ]
  profits = sum((result for result in results if result > 0), ZERO)
  losses = -sum((result for result in results if result < 0), ZERO)
  equity = figure('cross_margin_balance')
  free = min(
    figure('available'),
    figure('cross_available'),
    equity
    - max(abs(figure('cross_unrealised_pnl')), profits, losses)
    - figure('cross_initial_margin')
    - figure('cross_order_margin'),
  )
  return Collateral(
    equity=equity,
    free_collateral=max(free, ZERO) / (1 + LIQUIDATION_FEE * lever(row, name)),
  )


def margin_limits(
  limits: RemainingPositionLimit,
  *,
  contract: Contract,
  orders: Sequence[FuturesOrder],
  size: Decimal,
) -> RemainingPositionLimit:
  """`remaining_position_limit` with the open orders at their own price where it is above the
  mark: Gate does not say at which one they count.

  Args:
    orders: The account's open orders.
    size: Base units per contract.

  Raises:
    MissingData: Gate leaves out a size or a price.
  """
  name, mark = contract['name'], contract['mark_price']

  def left(limit: Decimal | None, side: Literal[1, -1]) -> Decimal | None:
    """What is left on one side."""
    if limit is not None:
      above = sum(
        (
          resting([order], name, side)
          * max(present(order.get('price'), name, 'price') - mark, ZERO)
          for order in orders
          if order.get('contract') == name
        ),
        ZERO,
      )
      return max(limit - above * size, ZERO)

  return RemainingPositionLimit(long=left(limits.long, 1), short=left(limits.short, -1))
