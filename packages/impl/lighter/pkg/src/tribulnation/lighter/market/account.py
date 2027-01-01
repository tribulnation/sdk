"""Positions, collateral buckets and leverage from the account endpoint.

Perpetual figures read the same fields in classic and unified accounts. Spot balances
depend on the mode, and only unified accounts are supported, as for Hyperliquid.
"""

from decimal import Decimal

from typing_extensions import Literal
from typed_lighter.api.account.get import DetailedAccount
from typed_lighter.api.markets.order_book_details import PerpsOrderBookDetail
from typed_lighter.schemas import AccountAsset, AccountPosition
from tribulnation.sdk.market import Balance, PerpCollateral, PerpPosition
from tribulnation.sdk.util import whole_leverage

from ..core import USDC, percent

CROSS, ISOLATED = 0, 1
"""Position margin modes."""
UNIFIED = 1
"""`account_trading_mode` of a unified account (USDC shared by spot and perps)."""
FRACTION_UNITS = 10_000
"""Fixed-point initial margin fractions (market details, `L2UpdateLeverage`) are in 1e-4."""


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


def order_free(acct: DetailedAccount, order_share: Decimal) -> Decimal:
  """What new orders may use of `cross_free`, with coins counted as they count for orders.

  Args:
    order_share: See `Shared.order_share`.
  """
  coins = acct['cross_asset_value'] - usdc_equity(acct)
  return cross_free(acct) - coins * (1 - order_share)


def cross_bucket(acct: DetailedAccount, order_share: Decimal) -> PerpCollateral:
  """The cross-margin bucket, from the account's cross figures. Free collateral is
  `order_free`."""
  equity = acct['cross_asset_value']
  notional = sum(
    (abs(p['position_value']) for p in acct['positions'] if p['margin_mode'] == CROSS),
    Decimal(0),
  )
  return PerpCollateral(
    equity=equity,
    free_collateral=order_free(acct, order_share),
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


def usdc_equity(acct: DetailedAccount) -> Decimal:
  """The account's USDC and the unrealized PnL of its cross positions: its cross equity
  less the coins used as margin."""
  row = balance_of(acct, USDC)
  pnl = sum(
    (p['unrealized_pnl'] for p in acct['positions'] if p['margin_mode'] == CROSS),
    Decimal(0),
  )
  return pnl + (row['margin_balance'] if row else Decimal(0))


def usdc_free(acct: DetailedAccount) -> Decimal:
  """What the account's USDC and the unrealized PnL of its cross positions leave above the
  cross initial requirement and what spot bids lock; negative when they do not cover them.

  The same as `cross_free` less the locks on an account with no other margin asset. Others
  count as nothing here: Lighter's figures value them above what new orders may use.
  """
  row = balance_of(acct, USDC)
  locked = row['locked_balance'] if row else Decimal(0)
  return usdc_equity(acct) - locked - acct['cross_initial_margin_requirement']


def spot_balance(acct: DetailedAccount, asset_id: int) -> Balance:
  """One asset's spot balance on a unified account, zero when it holds none.

  USDC lives in `margin_balance`, shared with perps. Free is the least of what is held and
  of `available_balance`, each less what resting bids lock, and `usdc_free`:
  `available_balance` alone counts unrealized profit, the free margin of isolated positions
  and other margin assets.

  Another asset enabled as margin (ETH) is its `balance` and `margin_balance` together,
  less what resting orders lock. Lighter does not publish how much of it the perpetuals
  need, nor the margin that orders use, so none of it is free unless no order rests and
  USDC alone covers the perpetuals.

  Any other asset is its spot balance less what resting orders lock.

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
  elif row['margin_mode'] == 'enabled' and asset_id == USDC:
    held = min(acct['available_balance'], row['margin_balance']) - row['locked_balance']
    return Balance(
      total=row['margin_balance'], free=max(min(held, usdc_free(acct)), Decimal(0))
    )
  elif row['margin_mode'] == 'enabled':
    total = row['balance'] + row['margin_balance']
    unneeded = acct['total_order_count'] == 0 and usdc_free(acct) >= 0
    return Balance(
      total=total, free=total - row['locked_balance'] if unneeded else Decimal(0)
    )
  else:
    return Balance(total=row['balance'], free=row['balance'] - row['locked_balance'])
