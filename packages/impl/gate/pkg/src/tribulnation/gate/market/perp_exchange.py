"""The perpetual exchange."""

from dataclasses import dataclass
from datetime import timedelta

from typing_extensions import Collection, Literal, Mapping, Sequence
from tribulnation.sdk.market import PerpExchange, PerpStats, Settings, Ticker

from .impl import parse
from .impl.mixin import LISTING_TTL, VenueMixin
from .perp_market import GatePerpMarket


@dataclass(frozen=True, kw_only=True)
class GatePerpExchange(VenueMixin, PerpExchange):
  """Every perpetual that Gate settles in USDT."""

  @property
  def exchange_id(self) -> Literal['perp']:
    """`perp`."""
    return 'perp'

  async def markets(self) -> Sequence[str]:
    """List Gate's USDT contracts."""
    return list(await self.contracts(ttl=LISTING_TTL))

  async def market(self, market_id: str, /) -> GatePerpMarket:
    """Open a contract.

    Raises:
      ValueError: Gate does not list it.
    """
    contracts = await self.contracts(ttl=LISTING_TTL)
    if market_id not in contracts:
      raise ValueError(f'Unknown Gate contract: {market_id}')
    return GatePerpMarket(
      client=self.client,
      testnet=self.testnet,
      cache=self.cache,
      symbol=market_id,
      size=contracts[market_id]['quanto_multiplier'],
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
