"""The perpetual and spot exchanges: discovery, bulk snapshots and exchange-wide history."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import asyncio

from typing_extensions import (
  AsyncIterable,
  ClassVar,
  Collection,
  Mapping,
  Sequence,
  overload,
)
from typed_ondo_perps.market_data.contracts import Contract
from typed_ondo_perps.spot.market_data.tickers import SpotTicker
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

from ..core import FUNDING_INTERVAL, Kind
from . import account, history
from .common import Public
from .markets import OndoPerpMarket, OndoSpotMarket


def parse_ticker(row: Contract | SpotTicker) -> Ticker:
  """A market's prices and 24h volumes. A price of zero means there is none."""
  return Ticker(
    last=row['lastPrice'] or None,
    bid=row['bid'] or None,
    ask=row['ask'] or None,
    base_volume_24h=row['baseVolume'],
    quote_volume_24h=row['quoteVolume'],
  )


@dataclass(frozen=True, kw_only=True)
class NativeExchange(Public, Exchange):
  """What both exchanges answer for their own kind of market."""

  KIND: ClassVar[Kind]

  @property
  def exchange_id(self) -> str:
    """The markets' kind: `perp` or `spot`."""
    return self.KIND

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
    """The account's fills, newest first, of one market or every market, delisted ones
    included."""
    async for page in history.trades_history(
      self.shared, market_id, self.KIND, start, end
    ):
      yield page


@dataclass(frozen=True, kw_only=True)
class OndoPerpExchange(NativeExchange, PerpExchange):
  """Every perpetual market, backed by the account's one cross-margin wallet."""

  KIND = 'perp'

  async def markets(self) -> Sequence[str]:
    """Every listed perpetual."""
    return list(await self.shared.perp_markets())

  async def market(self, market_id: str, /) -> OndoPerpMarket:
    """A perpetual by id, such as `XAU-USD.P`.

    Raises:
      ValueError: Ondo Perps lists no such perpetual.
    """
    market = OndoPerpMarket(shared=self.shared, symbol=market_id)
    await market.row()
    return market

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Last, bid, ask and 24h volumes, from one read. Ondo Perps sends no sizes at the
    best prices."""
    rows = await self.shared.contracts(ttl=ttl)
    return {
      market: parse_ticker(row)
      for market, row in rows.items()
      if markets is None or market in markets
    }

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Oracle price as the index, mark, funding estimate and open interest in base
    units."""
    prices, rows = await asyncio.gather(
      self.shared.mark_prices(ttl=ttl), self.shared.contracts(ttl=ttl)
    )
    return {
      market: PerpStats(
        index=prices[market]['oraclePrice'],
        mark=prices[market]['markPrice'],
        funding=row['nextFundingRate'],
        next_funding_time=row['nextFundingRateTimestamp'],
        funding_interval=FUNDING_INTERVAL,
        open_interest=row['openInterest'],
      )
      for market, row in rows.items()
      if market in prices and (markets is None or market in markets)
    }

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
    """The account's hourly funding, positive when received, of one market or every
    market."""
    async for page in history.funding_payments(self.shared, market_id, start, end):
      yield page

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """The account's one cross-margin wallet, whatever the market.

    Raises:
      ValueError: Ondo Perps lists no such perpetual.
    """
    if market_id is not None:
      await self.market(market_id)
    return await account.collateral(self.shared, ttl=ttl)


@dataclass(frozen=True, kw_only=True)
class OndoSpotExchange(NativeExchange, SpotExchange):
  """Every spot market."""

  KIND = 'spot'

  async def markets(self) -> Sequence[str]:
    """Every listed spot market."""
    return list(await self.shared.spot_markets())

  async def market(self, market_id: str, /) -> OndoSpotMarket:
    """A spot market by id, such as `SPY-USDC`.

    Raises:
      ValueError: Ondo Perps lists no such spot market.
    """
    market = OndoSpotMarket(shared=self.shared, symbol=market_id)
    await market.row()
    return market

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Last, bid, ask and 24h volumes, from one read. Ondo Perps sends no sizes at the
    best prices."""
    rows = await self.shared.spot_tickers(ttl=ttl)
    return {
      row['market']: parse_ticker(row)
      for row in rows
      if markets is None or row['market'] in markets
    }

  async def balance(self, asset: str, /, *, ttl: timedelta | None = None) -> Balance:
    """One asset's balance in the spot wallet, zero when it holds none."""
    return account.balance(await self.shared.spot_balances(ttl=ttl), asset)
