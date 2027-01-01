from typing_extensions import Any, Collection
from datetime import timedelta
from decimal import Decimal
import asyncio

from typed_hyperliquid.info.clearinghouse_state import (
  ClearinghouseState,
  PerpPosition,
  IsolatedLeverage,
)

from tribulnation.sdk.market import Balance, PerpCollateral, SpotBalances
from tribulnation.sdk.core import ApiError

from tribulnation.hyperliquid.core import wrap_exceptions
from .mixin import PerpMixin, PerpMarketMixin, Shared, SpotMixin, SpotMarketMixin

DEX_CONCURRENCY = 6
"""How many dexes' states are read at once: the venue rate-limits an address-scoped burst
across a dozen dexes. Mainnet has 6 on USDC, testnet hundreds."""


def cross_collateral(
  states: Collection[ClearinghouseState],
  *,
  spot_total: Decimal,
  free_collateral: Decimal,
) -> PerpCollateral:
  """A collateral token's CROSS margin bucket (unified account).

  In unified mode the real equity backing perps is the spot collateral token
  balance, not `crossMarginSummary.accountValue` (which only reflects USDC
  deposited into the perps engine). The cross positions of every dex on the token
  share it, and the margin of isolated positions is in it but backs only them.
  `free_collateral` is the balance minus its `hold` (see `spot_collateral`), so
  `initial_margin = equity - free_collateral` is the hold without isolated margin. The
  venue answers the balance and the states apart, so a move of an isolated position in
  between can leave less equity than free balance: the free part is then the equity.

  Args:
    states: The account's state on every dex whose collateral is the token.
    spot_total: The token's spot `total`.
    free_collateral: The token's spot `total - hold`.

  References:
    - [Unified account ratio](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/account-abstraction-modes)
  """
  isolated_margin = ntl = maintenance_margin = Decimal(0)
  for state in states:
    ntl += Decimal(state['crossMarginSummary']['totalNtlPos'])
    maintenance_margin += Decimal(state['crossMaintenanceMarginUsed'])
    for entry in state['assetPositions']:
      if entry['position']['leverage']['type'] == 'isolated':
        isolated_margin += Decimal(entry['position']['marginUsed'])
  equity = spot_total - isolated_margin
  free_collateral = min(free_collateral, equity)
  leverage = ntl / equity if equity > 0 else Decimal(0)
  return PerpCollateral(
    equity=equity,
    free_collateral=free_collateral,
    initial_margin=equity - free_collateral,
    maintenance_margin=maintenance_margin,
    leverage=leverage,
    margin_mode='cross',
  )


def isolated_collateral(
  pos: PerpPosition,
  leverage: IsolatedLeverage,
) -> PerpCollateral:
  """The per-market ISOLATED margin bucket for a single position.

  HL exposes no per-position maintenance-margin field, so we reconstruct it
  from the venue's documented margining rule: the maintenance margin fraction
  is `1 / (2 * maxLeverage)`, i.e. half the initial margin fraction at max
  leverage. Hence `maintenance_margin = positionValue / (2 * maxLeverage)`.
  This keeps `maintenance_ratio = maintenance_margin / equity` honest and
  consistent with the venue's `liquidationPx` (which is derived from the same
  rule). We prefer this over back-solving from `liquidationPx` because
  `liquidationPx` can be null (e.g. tiny/flat residuals) whereas
  `positionValue` and `maxLeverage` are always present.

  `equity` is `marginUsed`, the bucket's whole value at the mark, unrealized PnL
  included. (`leverage.rawUsd` is its cash leg, the value less the signed notional:
  negative for a leveraged long.) `initial_margin` is `positionValue / leverage`, and
  `free_collateral` the excess of equity over it, floored at 0.
  """
  equity = Decimal(pos['marginUsed'])
  position_value = Decimal(pos['positionValue'])
  initial_margin = position_value / leverage['value']
  free_collateral = max(equity - initial_margin, Decimal(0))
  max_leverage = Decimal(pos['maxLeverage'])
  maintenance_margin = (
    position_value / (2 * max_leverage) if max_leverage > 0 else Decimal(0)
  )
  return PerpCollateral(
    equity=equity,
    free_collateral=free_collateral,
    initial_margin=initial_margin,
    maintenance_margin=maintenance_margin,
    leverage=Decimal(leverage['value']),
    margin_mode='isolated',
  )


def spot_collateral(spot_state: Any, token_idx: int, /) -> tuple[Decimal, Decimal]:
  """`(equity, free)` of a unified account's collateral token: its spot `total` and `total - hold`.

  The spot clearinghouse is the source of truth for a unified account's trading
  balance, and its `hold` is what backs positions and open orders (initial margin
  included), so `total - hold` is what can be opened with or withdrawn, matching
  Hyperliquid's "available to trade". `tokenToAvailableAfterMaintenance` is not
  used: it only nets out maintenance margin, overstating opening capacity.
  """
  for balance in spot_state.get('balances', []):
    if int(balance['token']) == token_idx:
      total = Decimal(balance['total'])
      return total, total - Decimal(balance['hold'])
  return Decimal(0), Decimal(0)


async def token_states(
  shared: Shared, tokens: Collection[int], *, ttl: timedelta | None
) -> dict[str | None, ClearinghouseState]:
  """The account's state on every perpetual dex whose collateral is one of `tokens`.

  One small request per dex, `DEX_CONCURRENCY` at once, shared by every market of the
  account.

  Args:
    tokens: Spot token indices.
    ttl: How old a shared answer may be; `None` asks afresh (see `SharedReads`).
  """
  dexs = [dex for dex, t in (await shared.dex_tokens()).items() if t in tokens]
  limit = asyncio.Semaphore(DEX_CONCURRENCY)

  async def read(dex: str | None) -> ClearinghouseState:
    """One dex's state."""
    async with limit:
      return await shared.clearinghouse_state(dex, ttl=ttl)

  return dict(zip(dexs, await asyncio.gather(*(read(dex) for dex in dexs))))


async def _unified_cross_collateral(
  self: PerpMixin, *, ttl: timedelta | None
) -> PerpCollateral:
  """Fetch the unified cross collateral, asserting unified account mode."""
  mode = await self.shared.user_abstraction()
  if mode != 'unifiedAccount':
    raise ApiError(f'Only unified accounts are supported, got mode={mode!r}')

  dex_name = self.dex_name
  # The collateral token never changes: the cached meta serves.
  _, perp_meta, _ = await self.shared.load_perp_meta_for_dex(dex_name)
  collateral_token_idx = perp_meta['collateralToken']

  states, spot_state = await asyncio.gather(
    token_states(self.shared, {collateral_token_idx}, ttl=ttl),
    self.shared.spot_clearinghouse_state(ttl=ttl),
  )

  spot_total, free_collateral = spot_collateral(spot_state, collateral_token_idx)
  return cross_collateral(
    states.values(), spot_total=spot_total, free_collateral=free_collateral
  )


@wrap_exceptions
async def perp_exchange_collateral(
  self: PerpMixin, *, ttl: timedelta | None = None
) -> PerpCollateral:
  """Exchange-level bucket = the unified account CROSS pool."""
  return await _unified_cross_collateral(self, ttl=ttl)


@wrap_exceptions
async def perp_market_collateral(
  self: PerpMarketMixin, *, ttl: timedelta | None = None
) -> PerpCollateral:
  """Mode-aware bucket for a single perp market.

  Cross positions (and no position) share the account cross pool; isolated
  positions get their own bucket.
  """
  state = await self.shared.clearinghouse_state(self.dex_name, ttl=ttl)
  for entry in state['assetPositions']:
    pos = entry['position']
    if pos['coin'] == self.asset_name:
      leverage = pos['leverage']
      if leverage['type'] == 'isolated':
        return isolated_collateral(pos, leverage)
      break  # cross position → fall through to the cross pool
  return await _unified_cross_collateral(self, ttl=ttl)


def spot_balance(spot_state: Any, token_idx: int, /) -> Balance:
  """One token's spot balance: `total`, and `total - hold` as free (see `spot_collateral`)."""
  total, free = spot_collateral(spot_state, token_idx)
  return Balance(total=total, free=free)


@wrap_exceptions
async def spot_market_balances(
  self: SpotMarketMixin, *, ttl: timedelta | None = None
) -> SpotBalances:
  """The base and quote token balances, from one `spot_clearinghouse_state`.

  `hold` is what resting orders (and, for the collateral token, perp margin) lock, so
  `free` is what a sell (base) or a buy (quote) can spend.
  """
  state = await self.shared.spot_clearinghouse_state(ttl=ttl)
  return SpotBalances(
    base=spot_balance(state, self.base_meta['index']),
    quote=spot_balance(state, self.quote_meta['index']),
  )


@wrap_exceptions
async def spot_token_balance(
  self: SpotMixin, asset: str, /, *, ttl: timedelta | None = None
) -> Balance:
  """One token's spot balance by asset ID, the token index as a decimal string.

  Raises:
    ValueError: `asset` is not a token index.
  """
  if not asset.isdigit():
    raise ValueError(f'Hyperliquid asset IDs are token indices, got {asset!r}')
  state = await self.shared.spot_clearinghouse_state(ttl=ttl)
  return spot_balance(state, int(asset))
