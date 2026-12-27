"""The spot exchange."""

from dataclasses import dataclass
from datetime import timedelta

from typing_extensions import Collection, Literal, Mapping, Sequence
from tribulnation.sdk.market import Balance, Settings, SpotExchange, Ticker

from .impl import parse
from .impl.market import needs_account
from .impl.mixin import LISTING_TTL, VenueMixin
from .spot_market import GateSpotMarket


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
    """Not implemented yet."""
    return needs_account('balance')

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
