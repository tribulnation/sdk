"""The perpetual exchange."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import asyncio

from typing_extensions import (
  AsyncIterator,
  Collection,
  Literal,
  Mapping,
  Sequence,
  overload,
)
from tribulnation.sdk.core import SDK, PaginatedResponse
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

from tribulnation.gate.core import present
from .impl import account, history, parse
from .impl.mixin import LISTING_TTL, VenueMixin
from .impl.rules import contract_size
from .perp_market import GatePerpMarket


@dataclass(frozen=True, kw_only=True)
class GatePerpExchange(VenueMixin, PerpExchange):
  """Every perpetual that Gate settles in USDT."""

  @property
  def exchange_id(self) -> Literal['perp']:
    """`perp`."""
    return 'perp'

  async def markets(self) -> Sequence[str]:
    """List Gate's USDT contracts, without those that are closing or delisted."""
    return list(await self.contracts(ttl=LISTING_TTL))

  async def market(self, market_id: str, /) -> GatePerpMarket:
    """Open a contract, also one that is closing or delisted.

    Raises:
      ValueError: Gate has none of that name, or gives no size in the base asset for it.
    """
    row = await self.find_contract(market_id, ttl=LISTING_TTL)
    if row is None:
      raise ValueError(f'Unknown Gate contract: {market_id}')
    return GatePerpMarket(
      client=self.client,
      testnet=self.testnet,
      cache=self.cache,
      symbol=market_id,
      size=contract_size(row),
    )

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Fetch the tickers of the contracts, all in one request."""
    if markets is not None and not markets:
      return {}
    rows = await self.cache.reads.read(
      ('tickers', 'perp'),
      lambda: self.call_gate(lambda: self.client.futures.tickers('usdt')),
      ttl=ttl,
    )
    return {
      row['contract']: parse.perp_ticker(row)
      for row in rows
      if markets is None or row['contract'] in markets
    }

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Fetch index, mark, funding and open interest, in one request for any number."""
    if markets is not None and not markets:
      return {}
    return {
      id: parse.perp_stats(row)
      for id, row in (await self.contracts(ttl=ttl)).items()
      if markets is None or id in markets
    }

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """Fetch the pool of the cross positions, or the margin behind one contract.

    See `GatePerpMarket.perp_collateral`.
    """
    if market_id is not None:
      market = await self.market(market_id)
      return await market.perp_collateral(ttl=ttl)
    else:
      futures, rows = await asyncio.gather(
        self.futures_account(ttl=ttl), self.positions(ttl=ttl)
      )
      return account.cross_collateral(futures, rows)

  @overload
  def trades_history(
    self, market_id: None, /, start: datetime, end: datetime
  ) -> PaginatedResponse[ExchangeTrade]: ...

  @overload
  def trades_history(
    self, market_id: str, /, start: datetime, end: datetime
  ) -> PaginatedResponse[Trade]: ...

  @SDK.method
  @PaginatedResponse.lift
  async def trades_history(
    self, market_id: str | None, /, start: datetime, end: datetime
  ) -> AsyncIterator[Sequence[Trade]]:
    """Fetch the account's fills on one contract, or on all, delisted ones too.

    See `GatePerpMarket.trades_history`.

    Raises:
      MissingData: Gate gives no size for the contract of a fill.
    """
    if market_id is not None:
      market = await self.market(market_id)
      async for page in market.trades_history(start, end):
        yield page
    else:
      start, end = history.utc(start), history.utc(end)
      pages = history.perp_pages(self, start, end, contract=None)
      async for page in history.within(pages, start, end):
        trades: list[ExchangeTrade] = []
        for fill in page:
          id = fill.market_id
          row = present(await self.find_contract(id, ttl=LISTING_TTL), id, 'contract')
          trades.append(fill.exchange_trade(contract_size(row)))
        yield trades

  @overload
  def funding_payments(
    self, market_id: None, /, start: datetime, end: datetime
  ) -> PaginatedResponse[ExchangeFundingPayment]: ...

  @overload
  def funding_payments(
    self, market_id: str, /, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]: ...

  @SDK.method
  @PaginatedResponse.lift
  async def funding_payments(
    self, market_id: str | None, /, start: datetime, end: datetime
  ) -> AsyncIterator[Sequence[FundingPayment]]:
    """Fetch the account's funding on one contract, or on all, delisted ones too.

    Gate names the contract of a payment only since 2023-10-30. See
    `GatePerpMarket.funding_payments`.

    Raises:
      MissingData: Gate does not name the contract of a payment, as on older ones.
    """
    if market_id is not None:
      market = await self.market(market_id)
      async for page in market.funding_payments(start, end):
        yield page
    else:
      start, end = history.utc(start), history.utc(end)
      async for page in history.funding(self, start, end, contract=None):
        yield page
