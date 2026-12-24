"""The spot exchange."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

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
from .impl.mixin import VenueMixin
from .spot_market import OkxSpotMarket


@dataclass(frozen=True, kw_only=True)
class OkxSpotExchange(VenueMixin, SpotExchange):
  """Every pair that OKX lists. An account may not trade all of them."""

  @property
  def exchange_id(self) -> Literal['spot']:
    """`spot`."""
    return 'spot'

  async def markets(self) -> Sequence[str]:
    """List OKX's pairs."""
    return list((await self.listing('spot')).instruments)

  async def market(self, market_id: str, /) -> OkxSpotMarket:
    """Open a pair.

    Raises:
      ValueError: OKX does not list it.
    """
    return OkxSpotMarket(
      client=self.client,
      demo=self.demo,
      cache=self.cache,
      instrument=(await self.listing('spot')).get(market_id),
    )

  async def balance(self, asset: str, /, *, ttl: timedelta | None = None) -> Balance:
    """Fetch the trading account's cash in one currency; see `OkxSpotMarket.balances`."""
    return account.balance(await self.account_balance(ttl=ttl), asset)

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Fetch the tickers of the pairs, all in one request."""
    if markets is not None and not markets:
      return {}
    listed = (await self.listing('spot')).instruments
    rows = await self.cache.reads.read(
      ('tickers', 'spot'),
      lambda: self.call_okx(lambda: self.client.market.tickers('SPOT')),
      ttl=ttl,
    )
    return {
      row['instId']: parse.ticker(row, listed[row['instId']])
      for row in rows
      if row['instId'] in listed and (markets is None or row['instId'] in markets)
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
    """Fetch the account's fills on one pair, or on every pair, delisted ones too.

    See `OkxSpotMarket.trades_history`.
    """
    if market_id is not None:
      market = await self.market(market_id)
      async for page in market.trades_history(start, end):
        yield page
    else:
      history.check_bounds(start, end)
      account.check_spot_fills(await self.account_config())
      async for page in history.own_fills(self, 'SPOT', start, end):
        yield [parse.exchange_trade(row, Decimal(1)) for row in page]
