"""The perpetual exchange: discovery, bulk snapshots and the whole account's
history and collateral."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from typing_extensions import AsyncIterable, Collection, Mapping, Sequence, overload
from tribulnation.sdk.core import PaginatedResponse
from tribulnation.sdk.market import (
  ExchangeFundingPayment,
  ExchangeTrade,
  FundingPayment,
  PerpCollateral,
  PerpExchange,
  PerpStats,
  Settings,
  Ticker,
  Trade,
)

from . import account, history, stats
from .common import Public
from .markets import EdgexPerpMarket


@dataclass(frozen=True, kw_only=True)
class EdgexPerpExchange(Public, PerpExchange):
  """Every perpetual contract, on one account."""

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange."""
    return 'perp'

  async def markets(self) -> Sequence[str]:
    """The contracts edgeX displays, by name."""
    return stats.selected(None, await self.shared.load_contracts())

  async def market(self, market_id: str, /) -> EdgexPerpMarket:
    """A contract by name, hidden ones included: an account can hold one."""
    contract = await self.shared.contract(market_id)
    return EdgexPerpMarket(shared=self.shared, name=contract['contractName'])

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Tickers of the named contracts, or of every displayed one, from one snapshot of
    the ticker stream: edgeX's REST tickers have no bid or ask."""
    return await stats.tickers(self.shared, markets, ttl=ttl)

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Pricing and funding of the named contracts, or of every displayed one, from one
    request. edgeX's documents disagree on whether a settled rate is charged at that
    settlement or at the next, so the funding forecast may be one period late or early."""
    return await stats.perp_stats(self.shared, markets, ttl=ttl)

  @overload
  def trades_history(
    self, market_id: None, /, start: datetime, end: datetime
  ) -> PaginatedResponse[ExchangeTrade]: ...
  @overload
  def trades_history(
    self, market_id: str, /, start: datetime, end: datetime
  ) -> PaginatedResponse[Trade]: ...
  @PaginatedResponse.lift
  async def trades_history(
    self, market_id: str | None, /, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[Trade]]:
    """Personal fills of one contract or of every one; see
    `EdgexPerpMarket.trades_history`."""
    async for page in history.trades_history(self.shared, market_id, start, end):
      yield page

  @overload
  def funding_payments(
    self, market_id: None, /, start: datetime, end: datetime
  ) -> PaginatedResponse[ExchangeFundingPayment]: ...
  @overload
  def funding_payments(
    self, market_id: str, /, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]: ...
  @PaginatedResponse.lift
  async def funding_payments(
    self, market_id: str | None, /, start: datetime, end: datetime
  ) -> AsyncIterable[Sequence[FundingPayment]]:
    """Funding payments of one contract or of every one; see
    `EdgexPerpMarket.funding_payments`."""
    async for page in history.funding_payments(self.shared, market_id, start, end):
      yield page

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """The account's one cross pool; see `EdgexPerpMarket.perp_collateral`."""
    contract = None if market_id is None else await self.shared.contract(market_id)
    return account.perp_collateral(await self.shared.asset(ttl=ttl), contract)
