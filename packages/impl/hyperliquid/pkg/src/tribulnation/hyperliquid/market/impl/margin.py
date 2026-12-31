"""What `margin()` adds to the account reads: the accounts it refuses, and the venue's own order size as a cap."""

from collections.abc import Collection
from dataclasses import replace
from datetime import timedelta
from decimal import ROUND_DOWN, Decimal, localcontext
import asyncio

from typed_hyperliquid.info.clearinghouse_state import ClearinghouseState

from tribulnation.sdk.core import NotSupported
from tribulnation.sdk.market import Collateral, SpotBalances

from tribulnation.hyperliquid.core import wrap_exceptions
from .collateral import perp_market_collateral, spot_collateral, spot_market_balances
from .leverage import cross_allowed, perp_leverage
from .mixin import PerpMarketMixin, Shared, SpotMarketMixin
from .perps_position import parse_position


async def token_states(
  shared: Shared, tokens: Collection[int], *, ttl: timedelta | None
) -> dict[str | None, ClearinghouseState]:
  """The account's state on every perpetual dex whose collateral is one of `tokens`.

  One small request per dex, shared by every market of the account.

  Args:
    tokens: Spot token indices.
    ttl: How old a shared answer may be; `None` asks afresh (see `SharedReads`).
  """
  dexs = [d for d, token in (await shared.dex_tokens()).items() if token in tokens]
  states = await asyncio.gather(
    *(shared.clearinghouse_state(dex, ttl=ttl) for dex in dexs)
  )
  return dict(zip(dexs, states))


def order_size_cap(
  max_sizes: tuple[Decimal, Decimal],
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


@wrap_exceptions
async def perp_margin_funding(
  self: PerpMarketMixin, *, ttl: timedelta | None
) -> Collateral:
  """The unified pool, its free part capped by the venue's own largest order.

  Raises:
    NotSupported: The account is not unified, or the market or a position of the pool is
      isolated.
  """
  if (mode := await self.shared.user_abstraction()) != 'unifiedAccount':
    raise NotSupported(f'A Hyperliquid margin snapshot needs a unified account: {mode}')
  token = self.collateral_meta['index']
  collateral, data, leverage, states = await asyncio.gather(
    perp_market_collateral(self, ttl=ttl),
    self.shared.active_asset_data(self.asset_name, ttl=ttl),
    perp_leverage(self, ttl=ttl),
    token_states(self.shared, {token}, ttl=ttl),
  )
  setting = data.get('leverage')
  strict = self.asset_meta.get('marginMode') == 'strictIsolated'  # isolated only too
  if (
    strict
    or not cross_allowed(self.asset_meta)
    or setting is None
    or setting['type'] != 'cross'
  ):
    raise NotSupported(
      f'A Hyperliquid margin snapshot needs cross margin on the market: {self.asset_name}'
    )
  own = states.get(self.dex_name)
  if own is None:
    raise NotSupported(f'Hyperliquid does not list the dex of {self.asset_name}')
  if any(
    p['position']['leverage']['type'] != 'cross'
    for state in states.values()
    for p in state['assetPositions']
  ):
    raise NotSupported(
      'A Hyperliquid margin snapshot does not support isolated positions'
    )
  cap = order_size_cap(
    data['maxTradeSzs'],
    position=parse_position(own, self.asset_name).size,
    mark=data['markPx'],
    leverage=leverage,
  )
  return replace(collateral, free_collateral=min(collateral.free_collateral, cap))


@wrap_exceptions
async def perp_margin_ratio(self: PerpMarketMixin, *, ttl: timedelta | None) -> Decimal:
  """The maintenance ratio of the token's pool, over every dex that shares it.

  `perp_market_collateral` counts the maintenance margin of the market's dex only.
  `perp_margin_funding` refuses isolated margin, which would not be part of the equity.

  References:
    - [Account abstraction modes](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/account-abstraction-modes)
  """
  token = self.collateral_meta['index']
  spot, states = await asyncio.gather(
    self.shared.spot_clearinghouse_state(ttl=ttl),
    token_states(self.shared, {token}, ttl=ttl),
  )
  equity, _ = spot_collateral(spot, token)
  maintenance = sum(
    (Decimal(s['crossMaintenanceMarginUsed']) for s in states.values()), Decimal(0)
  )
  return maintenance / equity if equity > 0 else Decimal('Infinity')


@wrap_exceptions
async def perp_margin_mark(self: PerpMarketMixin, *, ttl: timedelta | None) -> Decimal:
  """The mark price that `activeAssetData` computed its order sizes at."""
  return (await self.shared.active_asset_data(self.asset_name, ttl=ttl))['markPx']


@wrap_exceptions
async def spot_margin_balances(
  self: SpotMarketMixin, *, ttl: timedelta | None
) -> SpotBalances:
  """`spot_market_balances`, where nothing but its holds limits what orders spend.

  A token that also backs perpetuals may have to leave 10% of their notional behind: the
  venue asks it of transfers out of the margin, and does not say if a spot order is one.
  Only `'disabled'` accounts keep the two wallets apart.

  Raises:
    NotSupported: The account uses portfolio margin, which borrows, or an unknown mode, or
      it has a perpetual position backed by one of the two tokens.
  """
  mode = await self.shared.user_abstraction()
  if mode == 'disabled':
    return await spot_market_balances(self, ttl=ttl)
  if mode not in ('unifiedAccount', 'default', 'dexAbstraction'):
    raise NotSupported(
      f'A Hyperliquid spot margin snapshot does not support account mode {mode!r}'
    )
  tokens = {self.base_meta['index'], self.quote_meta['index']}
  balances, states = await asyncio.gather(
    spot_market_balances(self, ttl=ttl), token_states(self.shared, tokens, ttl=ttl)
  )
  if any(state['assetPositions'] for state in states.values()):
    raise NotSupported(
      'A Hyperliquid spot margin snapshot does not support open perpetual positions '
      'backed by the same token'
    )
  return balances
