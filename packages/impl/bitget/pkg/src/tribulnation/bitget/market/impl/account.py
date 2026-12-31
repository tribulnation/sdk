"""Account-scoped reads -- balances, positions and margin -- in either account mode.

Classic keeps spot and futures balances in separate compartments (`spot.account.assets`
against `mix.account.get`, each with its own `available` semantics); UTA has one unified
pool (`account.assets`) every product line draws on. Each read below dispatches on the
account's detected mode.
"""

from typing_extensions import Collection, Literal, Mapping
from datetime import timedelta
from decimal import Decimal
import asyncio

from tribulnation.sdk.core import NotSupported
from tribulnation.sdk.market import Balance, PerpCollateral, PerpPosition, Position
from typed_bitget.classic.mix.account.get import MixAccountAsset
from typed_bitget.classic.spot.account.assets import SpotAccountAsset
from typed_bitget.uta.account.assets import AccountAsset, AccountAssets

from .mixin import MarketMixin, VenueMixin
from .parse import MARGIN_COIN, PERP, futures_product


async def uta_assets(self: VenueMixin) -> AccountAssets:
  """A UTA account's unified pool: equity, margin figures and per-coin balances."""
  return await self.call(lambda: self.client.uta.account.assets(validate=self.validate))


async def shared_uta_assets(
  self: VenueMixin, *, ttl: timedelta | None
) -> AccountAssets:
  """`uta_assets`, from one read shared by the client's spot markets."""
  return await self.cache.reads.read('uta.assets', lambda: uta_assets(self), ttl=ttl)


async def shared_classic_assets(
  self: VenueMixin, *, ttl: timedelta | None
) -> list[SpotAccountAsset]:
  """A Classic account's spot wallet, from one read shared by the client's spot markets."""
  return await self.cache.reads.read(
    'spot.assets',
    lambda: self.call(
      lambda: self.client.classic.spot.account.assets(validate=self.validate)
    ),
    ttl=ttl,
  )


async def uta_coin(self: VenueMixin, coin: str) -> AccountAsset | None:
  """One coin's row in a UTA account's unified pool, if it has one.

  The pool omits coins with a zero balance, so no row means nothing held.
  """
  assets = await uta_assets(self)
  return next((a for a in assets['assets'] if a['coin'] == coin), None)


async def spot_balances(
  self: VenueMixin, *, ttl: timedelta | None
) -> Mapping[str, Balance]:
  """Every coin's spot balance, from one read shared by the client's spot markets.

  On a UTA, `total` is what the pool owns of the coin, borrowed coins not yet sold
  included (`spot_holding`), never what it owes: a borrowed-and-sold short is the margin
  pair's position, so spot reads 0 for it rather than repeating the margin pair's figure.
  `free` is Bitget's `available`, floored at 0: Bitget reports it negative while the
  coin is owed.
  """

  if await self.is_uta():
    return {
      a['coin']: Balance(total=spot_holding(a), free=max(a['available'], Decimal(0)))
      for a in (await shared_uta_assets(self, ttl=ttl))['assets']
    }
  else:
    return {
      r['coin']: Balance(
        total=r['available'] + r['frozen'] + r['locked'], free=r['available']
      )
      for r in await shared_classic_assets(self, ttl=ttl)
    }


async def check_spot_margin(
  self: VenueMixin, coins: Collection[str], *, ttl: timedelta | None
):
  """Refuse an account whose `available` may be more than what spot orders can spend.

  With a position or a debt, Bitget bounds spot orders by the margin too, and `available`
  counts unrealized gains. Whether it counts a bonus is not documented. A Classic
  account keeps its spot wallet apart from futures, but has a restricted amount for copy
  trading. Reads the same answer as `spot_balances`.

  Raises:
    NotSupported: The account uses margin or owes a coin, or one of `coins` has a bonus or
      a restricted amount.
  """
  if await self.is_uta():
    pool = await shared_uta_assets(self, ttl=ttl)
    if any(pool[field] != 0 for field in ('imr', 'mmr', 'positionValue')) or any(
      a['debt'] != 0 for a in pool['assets']
    ):
      raise NotSupported(
        'A spot margin snapshot is not supported while the Bitget unified account has '
        'futures positions or orders, or debts: they lower what spot orders can spend'
      )
    if any(a['bonus'] != 0 for a in pool['assets'] if a['coin'] in coins):
      raise NotSupported(
        'A spot margin snapshot is not supported while Bitget holds a bonus in the '
        'pair: it does not say whether orders can spend it'
      )
  elif any(
    r['limitAvailable']
    for r in await shared_classic_assets(self, ttl=ttl)
    if r['coin'] in coins
  ):
    raise NotSupported(
      'A spot margin snapshot is not supported while Bitget restricts part of a balance '
      'of the pair (limitAvailable): it does not say whether orders can spend it'
    )


def coin_balance(balances: Mapping[str, Balance], coin: str) -> Balance:
  """One coin's balance; Bitget omits the coins it holds none of."""
  return balances.get(coin) or Balance(total=Decimal(0), free=Decimal(0))


async def spot_position(self: VenueMixin, base: str) -> Position:
  """The whole spot balance of one coin, as a position."""
  balances = await spot_balances(self, ttl=None)
  return Position(size=coin_balance(balances, base).total)


def margin_exposure(row: AccountAsset | None) -> Decimal:
  """Net holding of one coin in a UTA pool: what is owned less what is borrowed.

  Bitget's `balance` is documented as "net of borrowed amount", but it also leaves out
  what open orders lock: a resting margin sell of 10 LIT, auto-borrowed at placement,
  read `balance` -10, `debt` 10, `locked` 10 (confirmed live, 2026-11-21) while nothing
  had traded -- the borrowed 10 sits locked in the order. So the exposure is
  `balance + locked`: 0 while the sell rests, -10 once it fills (nothing locked then).
  No row means nothing held and nothing owed.
  """
  return row['balance'] + row['locked'] if row else Decimal(0)


def spot_holding(row: AccountAsset | None) -> Decimal:
  """What a UTA pool holds of one coin, debt not subtracted: `balance + locked + debt`.

  Bitget's `balance` is net of debt and excludes what orders lock, so a 548 LIT
  borrowed-and-sold short (`balance` -548, `debt` 548, nothing locked, live
  2026-11-21) holds 0, and 100 BTC with 10 in a resting sell holds 100.
  """
  return margin_exposure(row) + row['debt'] if row else Decimal(0)


async def margin_position(self: VenueMixin, base: str) -> Position:
  """The net base-coin exposure of a UTA spot-margin pair, negative when short.

  The unified pool holds one balance per coin, so this is the same coin whichever pair
  or product it was bought, sold or borrowed through: every margin pair of the coin
  reads the same figure, and it includes coins the spot markets hold. Interest accrues
  into `debt`, so it is in this figure before the ledger books it.
  """
  return Position(size=margin_exposure(await uta_coin(self, base)))


async def classic_mix_account(self: VenueMixin, symbol: str) -> MixAccountAsset:
  """A Classic account's USDT-margined futures wallet, as seen from one symbol."""
  return await self.call(
    lambda: self.client.classic.mix.account.get(
      symbol=symbol, product_type=PERP, margin_coin=MARGIN_COIN, validate=self.validate
    )
  )


async def perp_position(self: MarketMixin) -> PerpPosition:
  """The net position in one contract: signed size and average entry price.

  A hedge-mode account may hold a long and a short row at once; they are netted, with
  the entry price averaged by size.
  """
  rows: list[tuple[Literal['long', 'short'], Decimal, Decimal]] = []
  if await self.market_uta():
    positions = await self.call(
      lambda: self.client.uta.position.current_positions(
        futures_product(self.product), symbol=self.symbol, validate=self.validate
      )
    )
    rows = [
      (p['posSide'], Decimal(p['total']), Decimal(p['avgPrice']))
      for p in positions['list'] or []
    ]
  else:
    positions = await self.call(
      lambda: self.client.classic.mix.position.get(
        PERP, symbol=self.symbol, margin_coin=MARGIN_COIN, validate=self.validate
      )
    )
    rows = [(p['holdSide'], p['total'], p['openPriceAvg']) for p in positions]
  size = sum(
    (total if side == 'long' else -total for side, total, _ in rows), Decimal(0)
  )
  gross = sum((total for _, total, _ in rows), Decimal(0))
  if gross == 0:
    return PerpPosition()
  entry = sum((total * price for _, total, price in rows), Decimal(0)) / gross
  return PerpPosition(size=size, entry_price=entry)


def not_supported_classic_collateral() -> NotImplementedError:
  """Why a Classic account has no `PerpCollateral`."""
  return NotImplementedError(
    'not supported on a Classic account: `classic.mix.account.get` carries no '
    'initial or maintenance margin figure (only `available`, `accountEquity` and '
    '`crossedRiskRate`), and `PerpCollateral` requires both'
  )


async def uta_perp_collateral(
  self: VenueMixin, symbol: str | None = None
) -> PerpCollateral:
  """A UTA account's margin pool, with the margin mode configured for `symbol`.

  UTA runs one pool across every product line, so the figures are the same whatever
  the symbol; only `margin_mode` is symbol-specific. `account.settings` holds one row
  per (symbol, margin mode) rather than one per symbol (confirmed live: `BTCUSDT`
  listed both `crossed` and `isolated`); orders default to cross, so the symbol is
  `cross` unless it has only `isolated` rows.

  Free collateral is the effective (haircut) equity less the initial margin of open
  positions, never negative: `effEquity` alone counts margin already in use as free.
  """
  if symbol is None:
    assets = await uta_assets(self)
    mode: Literal['cross', 'isolated'] = 'cross'
  else:
    assets, settings = await asyncio.gather(
      uta_assets(self),
      self.call(lambda: self.client.uta.account.settings(validate=self.validate)),
    )
    modes = {
      c['marginMode'] for c in settings['symbolConfigList'] if c['symbol'] == symbol
    }
    mode = 'isolated' if modes == {'isolated'} else 'cross'
  return PerpCollateral(
    equity=assets['accountEquity'],
    free_collateral=max(assets['effEquity'] - assets['imr'], Decimal(0)),
    initial_margin=assets['imr'],
    maintenance_margin=assets['mmr'],
    leverage=assets['leverage'],
    margin_mode=mode,
  )
