"""The exchanges: discovery, tickers, the account's money and exchange-wide history."""

from abc import abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta

from typing_extensions import AsyncIterable, Collection, Mapping, Sequence, overload
from typed_bingx.spot.market.ticker import SpotTicker
from typed_bingx.swap.market.schemas import SwapTicker
from tribulnation.sdk.core import PaginatedResponse
from tribulnation.sdk.market import (
  Balance,
  Exchange,
  ExchangeFundingPayment,
  ExchangeTrade,
  FundingPayment,
  PerpCollateral,
  PerpExchange,
  PerpStats,
  Settings,
  SpotExchange,
  Ticker,
  Trade,
)

from . import history
from .collateral import in_use, pool_collateral
from .common import Coin, Public, parse_balance
from .markets import BingXSpotMarket
from .perp_market import BingXPerpMarket


LISTED = (1, 25)
"""The statuses of a contract that trades, and of one whose market is closed or that takes
no new positions."""


def parse_ticker(row: SpotTicker | SwapTicker) -> Ticker:
  """A ticker. For the side of an empty book BingX sends no price on spot, and 0 on
  perpetuals, as it does for a contract that never traded."""
  bid, ask = row.get('bidPrice') or None, row.get('askPrice') or None
  return Ticker(
    last=row['lastPrice'] or None,
    bid=bid,
    ask=ask,
    bid_qty=None if bid is None else row.get('bidQty'),
    ask_qty=None if ask is None else row.get('askQty'),
    base_volume_24h=row['volume'],
    quote_volume_24h=row['quoteVolume'],
  )


@dataclass(frozen=True, kw_only=True)
class NativeExchange(Public, Exchange):
  """What both exchanges answer from one request for every market."""

  @abstractmethod
  async def ticker_rows(
    self, *, ttl: timedelta | None
  ) -> Mapping[str, SpotTicker | SwapTicker]:
    """BingX's tickers by symbol."""

  async def wanted(self, markets: Collection[str] | None) -> Collection[str]:
    """The exchange's markets among `markets`, or all of them."""
    listed = await self.markets()
    return set(listed) if markets is None else set(listed).intersection(markets)

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Last price, best bid and ask, and 24h volumes, from one request for every market.
    Perpetuals whose market is closed are missing."""
    wanted = await self.wanted(markets)
    if not wanted:
      return {}
    rows = await self.ticker_rows(ttl=ttl)
    return {
      symbol: parse_ticker(row) for symbol, row in rows.items() if symbol in wanted
    }


@dataclass(frozen=True, kw_only=True)
class BingXSpotExchange(NativeExchange, SpotExchange):
  """Every spot pair, backed by the spot account."""

  @property
  def exchange_id(self) -> str:
    """The spot exchange."""
    return 'spot'

  async def markets(self) -> Sequence[str]:
    """Every pair that is online, by symbol, those closed to API trading included (see
    `rules().api`)."""
    rows = await self.shared.symbols()
    return [symbol for symbol, row in rows.items() if row['status'] == 1]

  async def market(self, market_id: str, /) -> BingXSpotMarket:
    """A pair by symbol.

    Raises:
      ValueError: BingX has no such pair online.
    """
    if market_id not in await self.markets():
      raise ValueError(f'Unknown BingX spot market: {market_id!r}')
    return BingXSpotMarket(shared=self.shared, symbol=market_id)

  async def ticker_rows(self, *, ttl: timedelta | None) -> Mapping[str, SpotTicker]:
    """Every pair's ticker."""
    return await self.shared.tickers(ttl=ttl)

  async def balance(self, asset: str, /, *, ttl: timedelta | None = None) -> Balance:
    """The spot account's balance, from one read of every asset."""
    return parse_balance(await self.shared.balances(ttl=ttl), asset)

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
    """The account's fills of the last 7 days, of one market or every market, oldest
    first. BingX keeps no older ones: an earlier `start` begins there."""
    async for page in history.trades_history(self.shared, market_id, start, end):
      yield page


@dataclass(frozen=True, kw_only=True)
class BingXPerpExchange(NativeExchange, PerpExchange):
  """The USDT-M perpetuals: every contract, or those of one coin."""

  coin: Coin | None = None
  """The coin whose contracts and pool to cover: exchange `perp.USDT` or `perp.USDC`.
  `None` covers both."""

  @property
  def exchange_id(self) -> str:
    """`perp`, or `perp.<coin>` for one coin's pool. Its markets are on `perp`."""
    return 'perp' if self.coin is None else f'perp.{self.coin}'

  @property
  def coins(self) -> Sequence[Coin]:
    """The settlement coins covered. Demo trading has USDT contracts only."""
    if self.coin is not None:
      return [self.coin]
    elif self.shared.demo:
      return ['USDT']
    else:
      return ['USDT', 'USDC']

  async def listed(self) -> Mapping[str, Coin]:
    """The settlement coin of every contract that trades or is closed for now."""
    rows = await self.shared.contracts()
    return {
      symbol: coin
      for symbol, row in rows.items()
      for coin in self.coins
      if row['currency'] == coin and row['status'] in LISTED
    }

  async def markets(self) -> Sequence[str]:
    """Every contract by symbol, those whose market is closed for now included (see
    `rules().api`)."""
    return list(await self.listed())

  async def market(self, market_id: str, /) -> BingXPerpMarket:
    """A contract by symbol.

    Raises:
      ValueError: BingX lists no such contract.
    """
    coin = (await self.listed()).get(market_id)
    if coin is None:
      raise ValueError(f'Unknown BingX perpetual: {market_id!r}')
    return BingXPerpMarket(shared=self.shared, symbol=market_id, settlement=coin)

  async def ticker_rows(self, *, ttl: timedelta | None) -> Mapping[str, SwapTicker]:
    """The ticker of every contract whose market is open."""
    return await self.shared.swap_tickers(ttl=ttl)

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Index, mark and next funding, from one request for every contract. No open
    interest: BingX gives its value and not the price it used. Contracts whose market is
    closed are missing."""
    wanted = await self.wanted(markets)
    if not wanted:
      return {}
    rows = await self.shared.premiums(ttl=ttl)
    return {
      symbol: PerpStats(
        index=row['indexPrice'],
        mark=row['markPrice'],
        funding=row['lastFundingRate'],
        next_funding_time=row['nextFundingTime'],
        funding_interval=timedelta(hours=row['fundingIntervalHours']),
      )
      for symbol, row in rows.items()
      if symbol in wanted
    }

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """The pool of the one coin in use, or a market's margin. An account without money has
    an empty pool.

    Raises:
      NotImplementedError: The account is in multi-assets mode, or uses both USDT and
        USDC: each has its own pool.
    """
    if market_id is not None:
      return await (await self.market(market_id)).perp_collateral(ttl=ttl)
    balances = await self.shared.swap_balances(ttl=ttl)
    rows = await self.shared.swap_positions(ttl=ttl)
    coins = [self.shared.margin_coin(coin) for coin in self.coins]
    used = [coin for coin in coins if in_use(coin, balances, rows)]
    if len(used) > 1:
      raise NotImplementedError(
        'BingX keeps USDT and USDC apart: ask for the collateral per market'
      )
    return pool_collateral(used[0] if used else coins[0], balances, rows)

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
    """The account's fills of the last 7 days, of one contract or every contract, oldest
    first within each settlement coin. BingX keeps no older ones: an earlier `start`
    begins there."""
    if market_id is None:
      pages = history.perp_trades_history(self.shared, None, self.coins, start, end)
    else:
      pages = (await self.market(market_id)).trades_history(start, end)
    async for page in pages:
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
    """The account's funding payments of the last 3 months, of one contract or every
    contract, positive when received. BingX keeps no older ones: an earlier `start`
    begins there."""
    if market_id is None:
      pages = history.funding_payments(self.shared, None, self.coins, start, end)
    else:
      pages = (await self.market(market_id)).funding_payments(start, end)
    async for page in pages:
      yield page
