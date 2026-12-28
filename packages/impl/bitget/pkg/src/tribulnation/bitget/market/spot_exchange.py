"""Bitget's spot exchange: every spot pair."""

from datetime import timedelta
from typing_extensions import Collection, Mapping, Sequence
from dataclasses import dataclass

from tribulnation.sdk.market import (
  Balance,
  Settings,
  SpotExchange as _SpotExchange,
  Ticker,
)

from .impl import (
  CATALOGUE_TTL,
  VenueMixin,
  coin_balance,
  parse_spot_ticker,
  spot_balances,
)
from .spot_market import SpotMarket


@dataclass(kw_only=True, frozen=True)
class SpotExchange(VenueMixin, _SpotExchange):
  """Bitget spot."""

  @property
  def exchange_id(self) -> str:
    return 'spot'

  async def markets(self) -> Sequence[str]:
    """List available spot pairs."""
    return list(await self.spot_symbols(max_age=CATALOGUE_TTL))

  async def market(self, market_id: str, /) -> SpotMarket:
    """Fetch a spot pair by symbol, e.g. `BTCUSDT`."""
    await self.spot_symbols()
    try:  # One listed since the catalogue was read is asked for by itself.
      await self.spot_symbol(market_id)
    except KeyError:
      raise ValueError(f'Unknown Bitget spot market: {market_id!r}') from None
    return SpotMarket(account=self.account, cache=self.cache, symbol=market_id)

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Fetch best bid/ask and last price for every spot pair in one call.

    Args:
      markets: Symbols to keep. `None` keeps every symbol.
      settings: Accepted for interface compatibility and ignored -- Bitget serves the
        whole book of tickers in one request either way.
    """
    tickers = await self.call(
      lambda: self.client.classic.spot.tickers(validate=self.validate)
    )
    wanted = None if markets is None else set(markets)
    return {
      t['symbol']: parse_spot_ticker(t)
      for t in tickers
      if wanted is None or t['symbol'] in wanted
    }

  async def balance(self, asset: str, /, *, ttl: timedelta | None = None) -> Balance:
    """One coin's balance, e.g. `USDT`; zero when the account holds none."""
    return coin_balance(await spot_balances(self, ttl=ttl), asset)
