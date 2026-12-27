"""The spot and perpetual exchanges: discovery and bulk snapshots."""

from dataclasses import dataclass
from datetime import timedelta

from typing_extensions import Collection, Mapping, Sequence
from tribulnation.sdk.market import (
  Balance,
  PerpExchange,
  PerpStats,
  Settings,
  SpotExchange,
  Ticker,
)

from . import account, stats
from .common import Public
from .markets import BitstampPerpMarket, BitstampSpotMarket


@dataclass(frozen=True, kw_only=True)
class BitstampSpotExchange(Public, SpotExchange):
  """Every spot market."""

  @property
  def exchange_id(self) -> str:
    """The spot exchange."""
    return 'spot'

  async def markets(self) -> Sequence[str]:
    """The name of every spot market, disabled ones included."""
    return await self.shared.listed('spot')

  async def market(self, market_id: str, /) -> BitstampSpotMarket:
    """A spot market by name.

    Raises:
      ValueError: Bitstamp lists no spot market of that name.
    """
    await self.shared.row(market_id, kind='spot')
    return BitstampSpotMarket(shared=self.shared, name=market_id)

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Last price, best bid and ask, and 24h base volume of spot markets, in one
    request. It is shared with the perpetual exchange for `ttl`."""
    return await stats.tickers(self.shared, markets, kind='spot', ttl=ttl)

  async def balance(self, asset: str, /, *, ttl: timedelta | None = None) -> Balance:
    """The balance of one asset, by its upper case code; zero when not held."""
    return await account.balance(self.private, asset, ttl=ttl)


@dataclass(frozen=True, kw_only=True)
class BitstampPerpExchange(Public, PerpExchange):
  """Every linear perpetual: public data only."""

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange."""
    return 'perp'

  async def markets(self) -> Sequence[str]:
    """The name of every perpetual, disabled ones included."""
    return await self.shared.listed('perp')

  async def market(self, market_id: str, /) -> BitstampPerpMarket:
    """A perpetual by name.

    Raises:
      ValueError: Bitstamp lists no perpetual of that name.
    """
    await self.shared.row(market_id, kind='perp')
    return BitstampPerpMarket(shared=self.shared, name=market_id)

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Last price, best bid and ask, and 24h base volume of perpetuals, in one request.
    It is shared with the spot exchange and `perp_stats` for `ttl`."""
    return await stats.tickers(self.shared, markets, kind='perp', ttl=ttl)

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Index, mark and base-unit open interest of perpetuals, in one request shared
    with `tickers` for `ttl`. The funding fields are `None`: that request does not have
    them. Use each market's `next_funding`."""
    return await stats.perp_stats(self.shared, markets, ttl=ttl)
