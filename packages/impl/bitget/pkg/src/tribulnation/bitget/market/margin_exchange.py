"""Bitget's cross spot-margin exchange on a Unified Trading Account: every margin pair."""

from datetime import datetime, timedelta
from typing_extensions import AsyncIterator, Collection, Mapping, Sequence
from dataclasses import dataclass
import asyncio

from tribulnation.sdk.core import PaginatedResponse
from tribulnation.sdk.market import (
  InterestPayment,
  MarginExchange as _MarginExchange,
  PerpCollateral,
  Settings,
  Ticker,
)

from .impl import (
  CATALOGUE_TTL,
  VenueMixin,
  interest_payments,
  parse_spot_ticker,
  uta_perp_collateral,
)
from .margin_market import MarginMarket


@dataclass(kw_only=True, frozen=True)
class MarginExchange(VenueMixin, _MarginExchange):
  """Bitget UTA cross spot margin (category `MARGIN`)."""

  @property
  def exchange_id(self) -> str:
    return 'margin'

  async def require_uta(self):
    """Refuse a Classic account, whose margin wallets this adapter does not read.

    Raises:
      NotImplementedError: The account is in Classic mode.
    """
    if not await self.is_uta():
      raise NotImplementedError(
        'Bitget spot margin is implemented for Unified Trading Accounts only.'
      )

  async def markets(self) -> Sequence[str]:
    """List the marginable pairs: the public UTA instrument catalogue's `MARGIN`
    rows (`/api/v3/market/instruments?category=MARGIN`)."""
    return list(await self.margin_instruments(max_age=CATALOGUE_TTL))

  async def market(self, market_id: str, /) -> MarginMarket:
    """Fetch a margin pair by symbol, e.g. `LITUSDT`.

    Without credentials the account is not checked: only public data is served.

    Raises:
      NotImplementedError: The account is in Classic mode.
    """
    if self.client.http_client.credentials is not None:
      await self.require_uta()
    await self.margin_instruments()
    try:  # One listed since the catalogue was read is asked for by itself.
      await self.margin_instrument(market_id)
    except KeyError:
      raise ValueError(f'Unknown Bitget margin market: {market_id!r}') from None
    return MarginMarket(account=self.account, cache=self.cache, symbol=market_id)

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Fetch best bid/ask and last price of every margin pair: its spot ticker.

    Args:
      markets: Symbols to keep. `None` keeps every margin pair.
      settings: Accepted for interface compatibility and ignored.
    """
    tickers, instruments = await asyncio.gather(
      self.call(lambda: self.client.classic.spot.tickers(validate=self.validate)),
      self.margin_instruments(),
    )
    wanted = (
      instruments.keys() if markets is None else instruments.keys() & set(markets)
    )
    return {t['symbol']: parse_spot_ticker(t) for t in tickers if t['symbol'] in wanted}

  async def collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """Fetch the unified pool every margin pair (and perpetual) draws on.

    Args:
      market_id: Accepted for symmetry; every pair reports the same pool.

    Raises:
      NotImplementedError: The account is in Classic mode.
    """
    await self.require_uta()
    return await uta_perp_collateral(self)

  def interest_payments(
    self, market_id: str | None, /, start: datetime, end: datetime
  ) -> PaginatedResponse[InterestPayment]:
    """Fetch borrow interest for one pair (`MarginMarket.interest_payments`: each
    coin's charges on one pair only), or with `market_id=None` for every coin the
    unified pool owes, USDT included.

    Raises:
      NotImplementedError: The account is in Classic mode.
    """

    async def pages() -> AsyncIterator[Sequence[InterestPayment]]:
      if market_id is None:
        await self.require_uta()
        async for page in interest_payments(self, start, end, coin=None):
          yield page
      else:
        market = await self.market(market_id)
        async for page in market.interest_payments(start, end):
          yield page

    return PaginatedResponse(pages())
