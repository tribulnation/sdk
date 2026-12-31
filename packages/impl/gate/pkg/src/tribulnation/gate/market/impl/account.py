"""The account in SDK terms: its modes, balances, positions, collateral and limits. No I/O."""

from decimal import Decimal

from typing_extensions import Literal, Mapping, Sequence
from typed_gate.futures.fee import FuturesFee
from typed_gate.futures.risk_limit_table import FuturesRiskLimitTier
from typed_gate.futures.risk_limit_tiers import FuturesLimitRiskTiers
from typed_gate.futures.schemas import FuturesAccount, FuturesOrder, Position
from typed_gate.spot.accounts import SpotAccount
from typed_gate.spot.batch_fee import SpotFee
from typed_gate.account.unified.mode import UnifiedModeSet
from tribulnation.sdk.core import ApiError, MissingData, NotSupported
from tribulnation.sdk.market import (
  Balance,
  Fees,
  PerpCollateral,
  PerpPosition,
  RemainingPositionLimit,
)

from tribulnation.gate.core import present

ZERO = Decimal(0)
FUTURES = 'the futures account'
"""How errors name the account, which has no market ID."""
MARGIN_MODES: Mapping[int, str] = {
  1: 'multi-currency margin',
  2: 'portfolio margin',
  3: 'single-currency margin',
}
"""The modes of a unified account, by the futures account's `margin_mode`."""


def check_spot(mode: UnifiedModeSet):
  """Refuse a unified account, whose spot balances include loans.

  Raises:
    NotSupported: The account is unified.
    MissingData: Gate does not send the mode.
  """
  name = present(mode.get('mode'), 'the account', 'mode')
  if name != 'classic':
    raise NotSupported(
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
  resting = [
    (
      present(order.get('size'), contract, 'size'),
      abs(present(order.get('left'), contract, 'left')),
    )
    for order in orders
    if order.get('contract') == contract
  ]
  bought = max(net, ZERO) + sum((left for size, left in resting if size > 0), ZERO)
  sold = max(-net, ZERO) + sum((left for size, left in resting if size < 0), ZERO)
  return RemainingPositionLimit(
    long=max(largest - bought * value, ZERO), short=max(largest - sold * value, ZERO)
  )
