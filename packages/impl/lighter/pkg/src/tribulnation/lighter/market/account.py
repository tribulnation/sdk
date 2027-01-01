"""Positions, collateral buckets and leverage from the account endpoint.

Perpetual figures read the same fields in classic and unified accounts. Spot balances
depend on the mode, and only unified accounts are supported, as for Hyperliquid.
"""

from decimal import Decimal

from typing_extensions import Literal
from typed_lighter.api.account.get import DetailedAccount
from typed_lighter.api.markets.order_book_details import (
  PerpsOrderBookDetail,
  SpotOrderBookDetail,
)
from typed_lighter.schemas import AccountAsset, AccountPosition
from tribulnation.sdk.core import NotSupported
from tribulnation.sdk.market import (
  Balance,
  PerpCollateral,
  PerpPosition,
  RemainingPositionLimit,
)
from tribulnation.sdk.util import whole_leverage

from ..core import USDC, percent

CROSS, ISOLATED = 0, 1
"""Position margin modes."""
UNIFIED = 1
"""`account_trading_mode` of a unified account (USDC shared by spot and perps)."""
FRACTION_UNITS = 10_000
"""Fixed-point initial margin fractions (market details, `L2UpdateLeverage`) are in 1e-4."""
MAX_BUY_PRICE = Decimal('1.05')
"""Highest price of a perpetual buy sent alone, times the mark (Lighter's fat-finger check,
which a batch skips)."""


def position_of(acct: DetailedAccount, market_id: int) -> AccountPosition | None:
  """The account's entry for a market; absent when it never traded it."""
  return next((p for p in acct['positions'] if p['market_id'] == market_id), None)


def perp_position(acct: DetailedAccount, market_id: int) -> PerpPosition:
  """The signed position, average entry and estimated liquidation price.

  `position` is unsigned beside `sign`. `liquidation_price` is `0` on flat entries and
  wherever the venue names no price (a cross long its collateral covers), which the
  SDK reports as `None`.
  """
  p = position_of(acct, market_id)
  if p is None:
    return PerpPosition()
  liquidation = p['liquidation_price']
  return PerpPosition(
    size=p['position'] * p['sign'],
    entry_price=p['avg_entry_price'],
    liquidation_price=liquidation if liquidation > 0 else None,
  )


def cross_free(acct: DetailedAccount) -> Decimal:
  """Cross equity above its initial requirement (the venue's `user_stats` cross
  `available_balance`). The account's own `available_balance` is not the cross figure:
  it adds every isolated position's free margin."""
  return acct['cross_asset_value'] - acct['cross_initial_margin_requirement']


def cross_bucket(acct: DetailedAccount) -> PerpCollateral:
  """The cross-margin bucket, from the account's cross figures."""
  equity = acct['cross_asset_value']
  notional = sum(
    (abs(p['position_value']) for p in acct['positions'] if p['margin_mode'] == CROSS),
    Decimal(0),
  )
  return PerpCollateral(
    equity=equity,
    free_collateral=cross_free(acct),
    initial_margin=acct['cross_initial_margin_requirement'],
    maintenance_margin=acct['cross_maintenance_margin_requirement'],
    leverage=notional / equity if equity > 0 else Decimal(0),
    margin_mode='cross',
  )


def isolated_bucket(p: AccountPosition, detail: PerpsOrderBookDetail) -> PerpCollateral:
  """One isolated position's bucket. The account reports its parts, not its totals:
  equity is `allocated_margin + unrealized_pnl`, and the requirements are the position
  value times the position's initial and the market's maintenance margin fractions.
  Checked live: the equity matches `user_stats`, the maintenance requirement reproduces
  `liquidation_price`, and margin removals are accepted up to the free figure."""
  notional = abs(p['position_value'])
  equity = p['allocated_margin'] + p['unrealized_pnl']
  initial = notional * percent(p['initial_margin_fraction'])
  return PerpCollateral(
    equity=equity,
    free_collateral=max(equity - initial, Decimal(0)),
    initial_margin=initial,
    maintenance_margin=notional * detail['maintenance_margin_fraction'] / 10_000,
    leverage=notional / equity if equity > 0 else Decimal(0),
    margin_mode='isolated',
  )


def market_bucket(
  acct: DetailedAccount, market_id: int, detail: PerpsOrderBookDetail
) -> PerpCollateral:
  """The bucket backing a market: its isolated position's, else cross."""
  p = position_of(acct, market_id)
  if p is not None and p['margin_mode'] == ISOLATED:
    return isolated_bucket(p, detail)
  return cross_bucket(acct)


def perp_leverage(
  acct: DetailedAccount, market_id: int, detail: PerpsOrderBookDetail
) -> Decimal:
  """`1 / initial margin fraction` for a market: the account's configured fraction
  (`initial_margin_fraction`, in percent), or the market's default fixed-point fraction
  (`default_initial_margin_fraction`, in 1/10000) for a market never configured. The
  same fraction applies to cross and isolated positions."""
  p = position_of(acct, market_id)
  if p is not None and p['initial_margin_fraction'] > 0:
    fraction = percent(p['initial_margin_fraction'])
  else:
    fraction = Decimal(detail['default_initial_margin_fraction']) / 10_000
  leverage = 1 / fraction
  if leverage == leverage.to_integral_value():
    return leverage.quantize(Decimal(1))  # `10`, not `1E+1`
  return leverage


def leverage_fraction(leverage: Decimal) -> int:
  """The `L2UpdateLeverage` initial margin fraction for `leverage`: `10_000 / leverage`.

  Only leverages dividing 10 000 convert exactly (`3` would be `3333.3`); the rest are
  refused rather than rounded to a setting the caller did not ask for.

  Raises:
    ValueError: `leverage` is not a positive whole number, or does not divide 10 000.
  """
  value = whole_leverage(leverage)
  fraction, rest = divmod(FRACTION_UNITS, value)
  if rest:
    raise ValueError(
      f'Lighter sets leverage as a whole 1/10000 margin fraction; {value}x is not one '
      '(the leverage must divide 10000)'
    )
  return fraction


def check_fraction(fraction: int, detail: PerpsOrderBookDetail):
  """Refuse a fraction below the market's `min_initial_margin_fraction`.

  Raises:
    ValueError: The leverage it stands for is above the market's maximum.
  """
  floor = detail['min_initial_margin_fraction']
  if fraction < floor:
    raise ValueError(
      f'Leverage {FRACTION_UNITS // fraction}x is above the Lighter market maximum of '
      f'{Decimal(FRACTION_UNITS) / floor:f}x'
    )


def isolated_only(detail: PerpsOrderBookDetail) -> bool:
  """Whether Lighter accepts only isolated margin on the market
  (`market_config.market_margin_mode`): orders on it are refused (`21613 invalid margin
  mode`) while the account has it on cross."""
  config = detail.get('market_config')
  return config is not None and config.get('market_margin_mode') == ISOLATED


def margin_mode(
  acct: DetailedAccount, market_id: int, detail: PerpsOrderBookDetail
) -> Literal['cross', 'isolated']:
  """The margin mode to configure the market with: isolated on an isolated-only market,
  else its position entry's, else cross, the venue's default for a market the account
  never configured."""
  if isolated_only(detail):
    return 'isolated'
  p = position_of(acct, market_id)
  return 'isolated' if p is not None and p['margin_mode'] == ISOLATED else 'cross'


def balance_of(acct: DetailedAccount, asset_id: int) -> AccountAsset | None:
  """The account's balance row of one asset, if it holds any."""
  return next((a for a in acct['assets'] if a['asset_id'] == asset_id), None)


def spot_balance(acct: DetailedAccount, asset_id: int) -> Balance:
  """One asset's spot balance on a unified account, zero when it holds none.

  A margin-enabled asset (USDC) lives in `margin_balance`, shared with perps. Resting
  bids lock `locked_balance`, which `available_balance` does not reflect, so a spot order
  can spend `available_balance - locked_balance`. Any other asset is its spot balance
  less what resting orders lock.

  Raises:
    NotImplementedError: The account is in classic mode, whose separate spot balances
      are not mapped.
  """
  if acct['account_trading_mode'] != UNIFIED:
    raise NotImplementedError(
      'Lighter spot balances support unified accounts only; this account is classic'
    )
  row = balance_of(acct, asset_id)
  if row is None:
    return Balance(total=Decimal(0), free=Decimal(0))
  elif row['margin_mode'] == 'enabled':
    return Balance(
      total=row['margin_balance'],
      free=max(acct['available_balance'] - row['locked_balance'], Decimal(0)),
    )
  else:
    return Balance(total=row['balance'], free=row['balance'] - row['locked_balance'])


def open_orders(acct: DetailedAccount) -> int:
  """How many orders the account has open at least. Lighter does not say whether the total
  includes the isolated and the untriggered ones."""
  return max(
    acct['total_order_count'],
    acct['total_isolated_order_count'],
    acct['pending_order_count'],
  )


def perp_refusal(
  acct: DetailedAccount,
  market_id: int,
  detail: PerpsOrderBookDetail,
  *,
  leverage: Decimal,
) -> str | None:
  """Why the account's reads do not say what it can order on a perpetual, for `margin()`;
  `None` when they do.

  Args:
    leverage: The leverage the snapshot would size with.
  """
  config = detail.get('market_config')
  allowed = min(
    perp_leverage(acct, market_id, detail),
    Decimal(FRACTION_UNITS) / detail['min_initial_margin_fraction'],
  )
  if detail['status'] != 'active' or (config and config.get('force_reduce_only')):
    return 'the market does not take every order now'
  elif margin_mode(acct, market_id, detail) == 'isolated':
    return 'its margin is isolated'
  elif any(
    a['asset_id'] != USDC and a['margin_mode'] == 'enabled' and a['margin_balance'] > 0
    for a in acct['assets']
  ):
    return 'assets other than USDC back the account'
  elif cross_free(acct) < 0:
    return 'the account is below its initial margin'
  elif leverage > allowed:
    return f'the market now allows {allowed:f}x at most'


def order_room(
  acct: DetailedAccount,
  market_id: int,
  detail: PerpsOrderBookDetail,
  limits: RemainingPositionLimit,
) -> RemainingPositionLimit:
  """How much one order may open per direction under `order_quote_limit`, for `margin()`. An
  order that turns the position around uses a part of that to close it, counted at the
  highest price a buy sent alone may have: an order priced above it, a sell or a buy in a
  batch, can be worth more than the limit.

  Raises:
    NotSupported: The position is worth more than one order may be.
  """
  p, cap = position_of(acct, market_id), detail['order_quote_limit']
  value = abs(p['position_value']) * MAX_BUY_PRICE if p is not None else Decimal(0)
  short = p is not None and p['sign'] < 0
  long_cap, short_cap = (cap - value, cap) if short else (cap, cap - value)
  if value > cap:
    raise NotSupported(
      f'No Lighter margin snapshot of market {market_id}: one order cannot close the '
      'position'
    )
  return RemainingPositionLimit(
    long=long_cap if limits.long is None else min(limits.long, long_cap),
    short=short_cap if limits.short is None else min(limits.short, short_cap),
  )


def spot_refusal(
  acct: DetailedAccount, detail: SpotOrderBookDetail, *assets: int
) -> str | None:
  """Why the account's reads do not say what it can spend of a pair's assets, for
  `margin()`; `None` when they do."""
  rows = [balance_of(acct, asset) for asset in assets]
  if detail['status'] != 'active':
    return 'the market does not take orders now'
  elif acct['account_trading_mode'] != UNIFIED:
    return 'the account is classic, and only unified ones are read'
  elif any(
    row is not None and row['asset_id'] != USDC and row['margin_mode'] != 'disabled'
    for row in rows
  ):
    return (
      'an asset of the pair also counts for perpetuals, and what is free is not read'
    )
  elif open_orders(acct) > 0:
    return 'open orders may use margin that the account does not report'


def usdc_free(acct: DetailedAccount) -> Decimal:
  """What the account's USDC and the unrealized PnL of its cross positions leave above the
  cross initial requirement and what spot bids lock; negative when they do not cover them.

  The same as `cross_free` less the locks on an account with no other margin asset. Others
  count as nothing here: Lighter's figures value them above what new orders may use.
  """
  row = balance_of(acct, USDC)
  usdc = row['margin_balance'] - row['locked_balance'] if row else Decimal(0)
  pnl = sum(
    (p['unrealized_pnl'] for p in acct['positions'] if p['margin_mode'] == CROSS),
    Decimal(0),
  )
  return usdc + pnl - acct['cross_initial_margin_requirement']


def spendable(acct: DetailedAccount, asset_id: int) -> Balance:
  """An asset's balance with only what a spot order can surely spend as free, for
  `margin()`.

  Of USDC, which perpetuals share, that is the least of what the account holds, its
  available balance, each less what orders lock, and `usdc_free`: the available balance
  alone counts unrealized profit, the free margin of isolated positions and other margin
  assets.
  """
  balance, row = spot_balance(acct, asset_id), balance_of(acct, asset_id)
  if row is not None and row['margin_mode'] == 'enabled':
    held = min(acct['available_balance'], row['margin_balance']) - row['locked_balance']
    return Balance(
      total=balance.total, free=max(min(held, usdc_free(acct)), Decimal(0))
    )
  else:
    return balance
