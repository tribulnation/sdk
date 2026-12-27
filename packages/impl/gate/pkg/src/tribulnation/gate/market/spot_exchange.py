"""The spot exchange."""

from dataclasses import dataclass
from datetime import datetime, timedelta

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
  Balance,
  ExchangeTrade,
  Settings,
  SpotExchange,
  Ticker,
  Trade,
)

from .impl import account, history, parse
from .impl.mixin import LISTING_TTL, VenueMixin
from .spot_market import UNIT, GateSpotMarket


@dataclass(frozen=True, kw_only=True)
class GateSpotExchange(VenueMixin, SpotExchange):
  """Every pair that Gate lists."""

  @property
  def exchange_id(self) -> Literal['spot']:
    """`spot`."""
    return 'spot'

  async def markets(self) -> Sequence[str]:
    """List Gate's pairs."""
    return list(await self.pairs(ttl=LISTING_TTL))

  async def market(self, market_id: str, /) -> GateSpotMarket:
    """Open a pair.

    Raises:
      ValueError: Gate does not list it.
    """
    if market_id not in await self.pairs(ttl=LISTING_TTL):
      raise ValueError(f'Unknown Gate pair: {market_id}')
    return GateSpotMarket(
      client=self.client, testnet=self.testnet, cache=self.cache, symbol=market_id
    )

  async def balance(self, asset: str, /, *, ttl: timedelta | None = None) -> Balance:
    """Fetch the spot balance of one currency; see `GateSpotMarket.balances`."""
    return account.balance(await self.spot_accounts(ttl=ttl), asset)

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Fetch the tickers of the pairs, all in one request. Gate sends no sizes of the best
    levels."""
    if markets is not None and not markets:
      return {}
    rows = await self.cache.reads.read(
      ('tickers', 'spot'), lambda: self.call_gate(self.client.spot.tickers), ttl=ttl
    )
    return {
      row['currency_pair']: parse.spot_ticker(row)
      for row in rows
      if markets is None or row['currency_pair'] in markets
    }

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
    """Fetch the account's fills on one pair, or on every pair.

    See `GateSpotMarket.trades_history`.
    """
    if market_id is not None:
      market = await self.market(market_id)
      async for page in market.trades_history(start, end):
        yield page
    else:
      start, end = history.utc(start), history.utc(end)
      pages = history.spot_pages(self, start, end, pair=None)
      async for page in history.within(pages, start, end):
        yield [fill.exchange_trade(UNIT) for fill in page]
