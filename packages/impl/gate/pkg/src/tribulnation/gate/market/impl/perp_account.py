"""The account on one contract: its position, margin, leverage and limits."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
import asyncio

from typing_extensions import ClassVar, Sequence
from typed_gate.futures.risk_limit_table import FuturesRiskLimitTier
from typed_gate.futures.risk_limit_tiers import FuturesLimitRiskTiers
from typed_gate.futures.schemas import Contract, FuturesOrder, Position
from tribulnation.sdk.core import Error, LeverageNotSet
from tribulnation.sdk.market import (
  POSITION_LIMIT_TTL,
  Collateral,
  PerpCollateral,
  PerpMarket,
  PerpPosition,
  RemainingPositionLimit,
)
from tribulnation.sdk.util import whole_leverage

from tribulnation.gate.core import present
from . import account
from .errors import NO_CHANGE, NO_POSITION, error_code
from .market import GateTradingMarket
from .mixin import FUTURES_ACCOUNT, LISTING_TTL, MODES_TTL, POSITIONS, find
from .rules import contract_size


@dataclass(frozen=True, kw_only=True)
class GatePerpAccount(GateTradingMarket, PerpMarket):
  """What the futures account has on one contract."""

  COMPOSES_MARGIN: ClassVar[bool] = True
  # Gate's margin formula nets an order against the position, but a help page says that a
  # position must be closed before the other side is opened.
  MARGIN_TURNS_AROUND: ClassVar[bool] = False

  async def listed(self, *, ttl: timedelta | None) -> Contract:
    """The contract in Gate's lists, which every market shares.

    Raises:
      ValueError: It is in none, or its size is no longer the one that this market was
        opened with.
    """
    row = await self.find_contract(self.symbol, ttl=ttl)
    if row is None:
      raise ValueError(f'Unknown Gate contract: {self.symbol}')
    if contract_size(row) != self.size:
      raise ValueError(
        f'The size of Gate contract {self.symbol} changed: open the market again'
      )
    return row

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """Fetch the net position: long and short added up, in every account mode.

    With both there is no `liquidation_price`.
    """
    return account.position(await self.positions(ttl=ttl), self.symbol, self.size)

  async def position_row(self, *, ttl: timedelta | None) -> Position | None:
    """The contract's position and leverage, `None` when Gate has neither."""
    for row in await self.positions(ttl=ttl):
      if row.get('contract') == self.symbol:
        return row
    # The list can leave it out while flat.
    return await self.cache.reads.read(
      (POSITIONS, self.symbol),
      lambda: find(
        self,
        lambda: self.client.futures.position(self.symbol, settle='usdt'),
        NO_POSITION,
      ),
      ttl=ttl,
    )

  async def leverage_row(self, *, ttl: timedelta | None) -> Position:
    """The contract's position and leverage.

    Raises:
      LeverageNotSet: Gate has neither.
    """
    row = await self.position_row(ttl=ttl)
    if row is None:
      raise LeverageNotSet(
        f'Gate has no leverage for {self.symbol} yet: set one with set_leverage()'
      )
    return row

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Fetch the margin behind the contract: the pool of the cross positions, or its own
    when the position is isolated.

    The pool's `initial_margin` is Gate's cross initial margin. Gate does not say whether
    that counts open orders, for which it has a separate figure, left out here. An isolated
    position's `equity` is its margin and its unrealized profit and loss.

    Raises:
      NotImplementedError: The futures account is unified, or not in one-way mode.
      MissingData: Gate leaves out a figure.
    """
    futures, rows = await asyncio.gather(
      self.futures_account(ttl=ttl), self.positions(ttl=ttl)
    )
    for row, _ in account.held(rows, self.symbol):
      if account.margin_mode(row, self.symbol) == 'isolated':
        return account.isolated_collateral(row, self.symbol)
    return account.cross_collateral(futures, rows)

  async def collateral_id(self) -> str:
    """The futures account's ID, `<account>:perp`: a classic account keeps it apart from
    the spot balance.

    Raises:
      NotImplementedError: The futures account is unified, or not in one-way mode.
    """
    await self.futures_account(ttl=MODES_TTL)
    return f'{self.account_id}:perp'

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """Fetch the contract's leverage, in its margin mode.

    Raises:
      NotImplementedError: The futures account is unified, or not in one-way mode.
      LeverageNotSet: Gate has none for this account yet.
      MissingData: Gate leaves it out.
    """
    await self.trading_account(ttl=MODES_TTL)
    return account.lever(await self.leverage_row(ttl=ttl), self.symbol)

  async def set_leverage(self, leverage: Decimal) -> None:
    """Set the contract's leverage, in whole multiples, keeping its margin mode: cross if
    it was never used.

    Raises:
      ValueError: `leverage` is not whole, or out of the contract's bounds.
      NotImplementedError: The futures account is unified, or not in one-way mode.
    """
    value = Decimal(whole_leverage(leverage))
    contract = await self.listed(ttl=LISTING_TTL)
    lowest, highest = contract['leverage_min'], contract['leverage_max']
    if not lowest <= value <= highest:
      raise ValueError(
        f'Leverage {value} is out of the bounds of {self.symbol}, {lowest} to {highest}'
      )
    await self.trading_account(ttl=MODES_TTL)
    mode = account.margin_mode(await self.position_row(ttl=None), self.symbol)
    try:
      await self.call_gate(
        lambda: self.client.futures.update_contract_position_leverage(
          self.symbol, leverage=value, margin_mode=mode, settle='usdt'
        )
      )
    except Error as exc:
      if error_code(exc) != NO_CHANGE or await self.leverage() != value:
        raise
    finally:
      self.cache.reads.forget(FUTURES_ACCOUNT)
      self.cache.reads.forget(POSITIONS)
      self.cache.reads.forget((POSITIONS, self.symbol))

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    """Fetch what is free times the leverage: free in the cross pool, or in the account for
    an isolated contract, whose margin comes from there.

    Raises:
      NotImplementedError: The futures account is unified, or not in one-way mode.
      LeverageNotSet: Gate has none for this account yet.
      MissingData: Gate leaves out a figure.
    """
    futures = await self.trading_account(ttl=ttl)
    row = await self.leverage_row(ttl=ttl)
    isolated = account.margin_mode(row, self.symbol) == 'isolated'
    field = 'available' if isolated else 'cross_available'
    free = present(futures.get(field), account.FUTURES, field)
    return max(free, account.ZERO) * account.lever(row, self.symbol)

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> RemainingPositionLimit:
    """Fetch how much more position Gate's risk limit lets the account open, per direction.

    The largest limit at the contract's leverage, less the position and the open orders of
    that direction: Gate does not say whether orders count.

    Raises:
      NotImplementedError: The futures account is unified, or not in one-way mode.
      LeverageNotSet: Gate has none for this account yet, and the limit depends on it.
      MissingData: Gate leaves out a figure.
    """
    await self.trading_account(ttl=MODES_TTL)
    row = await self.leverage_row(ttl=ttl)
    contract, positions, orders, tiers = await asyncio.gather(
      self.listed(ttl=ttl),
      self.positions(ttl=ttl),
      self.every_open_order(ttl=ttl),
      self.tiers(row.get('risk_limit_table')),
    )
    return account.remaining_position_limit(
      tiers,
      leverage=account.lever(row, self.symbol),
      contract=self.symbol,
      positions=positions,
      orders=orders,
      value=self.size * contract['mark_price'],
    )

  async def every_open_order(self, *, ttl: timedelta | None) -> Sequence[FuturesOrder]:
    """The account's open orders on every contract."""
    return await self.cache.reads.read(
      'open_orders', lambda: self.pending_orders(None), ttl=ttl
    )

  async def margin_funding(self, *, ttl: timedelta | None) -> Collateral:
    """What the cross pool has for new orders here (see `account.margin_funding`).

    Raises:
      NotSupported: The contract is in isolated margin, the account has trial funds that
        the contract does not take, or the orders that close the position are larger than
        it.
      NotImplementedError: The futures account is unified, or not in one-way mode.
      LeverageNotSet: Gate has none for this account yet.
      MissingData: Gate leaves out a figure.
    """
    futures, row, contract, positions, orders = await asyncio.gather(
      self.trading_account(ttl=ttl),
      self.leverage_row(ttl=ttl),
      self.listed(ttl=ttl),
      self.positions(ttl=ttl),
      self.every_open_order(ttl=ttl),
    )
    return account.margin_funding(
      futures, row, contract=contract, positions=positions, orders=orders
    )

  async def margin_limits(self, *, ttl: timedelta | None) -> RemainingPositionLimit:
    """What the risk limit lets an order open (see `account.margin_limits`).

    Raises:
      MissingData: Gate leaves out a figure.
    """
    limits, contract, orders = await asyncio.gather(
      self.remaining_position_limit(ttl=ttl),
      self.listed(ttl=ttl),
      self.every_open_order(ttl=ttl),
    )
    return account.margin_limits(
      limits, contract=contract, orders=orders, size=self.size
    )

  async def margin_mark(self, *, ttl: timedelta | None) -> Decimal:
    """The contract's mark price."""
    return (await self.listed(ttl=ttl))['mark_price']

  async def tiers(
    self, table: str | None
  ) -> Sequence[FuturesRiskLimitTier] | Sequence[FuturesLimitRiskTiers]:
    """The risk limits per leverage: of the account's own table when Gate names one, else of
    the contract."""
    futures = self.client.futures
    if table:
      return await self.cache.reads.read(
        ('risk_limit_table', table),
        lambda: self.call_gate(lambda: futures.risk_limit_table(table, settle='usdt')),
        ttl=LISTING_TTL,
      )
    else:
      return await self.cache.reads.read(
        ('risk_limit_tiers', self.symbol),
        lambda: self.call_gate(
          lambda: futures.risk_limit_tiers('usdt', contract=self.symbol)
        ),
        ttl=LISTING_TTL,
      )
