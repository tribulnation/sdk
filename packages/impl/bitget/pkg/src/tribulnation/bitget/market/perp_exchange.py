"""Bitget's perpetual exchanges, with separate discovery for each product line."""

from datetime import timedelta
from typing_extensions import Collection, Mapping, Sequence
from dataclasses import dataclass
import asyncio

from tribulnation.sdk.market import (
  PerpCollateral,
  PerpExchange as _PerpExchange,
  PerpStats,
  Settings,
  Ticker,
)

from .impl import (
  CATALOGUE_TTL,
  PERP,
  VenueMixin,
  parse_perp_stats,
  parse_perp_ticker,
  uta_perp_collateral,
)
from .impl.account import not_supported_classic_collateral
from .impl.parse import PerpProduct, perp_exchange_id
from .perp_market import PerpMarket


@dataclass(kw_only=True, frozen=True)
class PerpExchange(VenueMixin, _PerpExchange):
  """One native futures product, with dated delivery contracts excluded."""

  product: PerpProduct = PERP

  @property
  def exchange_id(self) -> str:
    return perp_exchange_id(self.product)

  async def markets(self) -> Sequence[str]:
    """List available perpetual contracts."""
    return list(await self.perp_contracts(self.product, max_age=CATALOGUE_TTL))

  async def market(self, market_id: str, /) -> PerpMarket:
    """Fetch a perpetual contract by symbol, e.g. `BTCUSDT`."""
    await self.perp_contracts(self.product)
    try:  # One listed since the catalogue was read is asked for by itself.
      await self.perp_contract(self.product, market_id)
    except KeyError:
      raise ValueError(f'Unknown Bitget perpetual market: {market_id!r}') from None
    return PerpMarket(
      account=self.account,
      cache=self.cache,
      symbol=market_id,
      perp_product=self.product,
    )

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Fetch best bid/ask and last price for every perpetual in one call.

    Args:
      markets: Symbols to keep. `None` keeps every perpetual.
      settings: Accepted for interface compatibility and ignored -- Bitget serves the
        whole book of tickers in one request either way.
    """
    if markets is not None and not markets:
      return {}
    rows, contracts = await asyncio.gather(
      self.call(
        lambda: self.client.classic.mix.market.tickers(
          self.product, validate=self.validate
        )
      ),
      self.perp_contracts(self.product),
    )
    wanted = contracts.keys() if markets is None else contracts.keys() & set(markets)
    return {t['symbol']: parse_perp_ticker(t) for t in rows if t['symbol'] in wanted}

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Fetch pricing and funding stats for every perpetual in two calls.

    The ticker listing carries index, mark, the current rate and open interest; the
    settlement time and interval come from the UTA v3 public funding-rate listing,
    which serves every account mode (its Classic v2 twin fails validation on the
    whole universe, see `PerpMarket.next_funding`).

    Args:
      markets: Symbols to keep. `None` keeps every perpetual.
      settings: Accepted for interface compatibility and ignored -- Bitget reports the
        index price directly, so there is no oracle-vs-mark choice to make.
    """
    if markets is not None and not markets:
      return {}
    rows, rates, contracts = await asyncio.gather(
      self.call(
        lambda: self.client.classic.mix.market.tickers(
          self.product, validate=self.validate
        )
      ),
      self.call(
        lambda: self.client.uta.market.funding_rate.current(
          self.product, validate=self.validate
        )
      ),
      self.perp_contracts(self.product),
    )
    funding = {r['symbol']: r for r in rates}
    wanted = contracts.keys() if markets is None else contracts.keys() & set(markets)
    return {
      t['symbol']: parse_perp_stats(t, funding.get(t['symbol']))
      for t in rows
      if t['symbol'] in wanted
    }

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """Fetch perpetual collateral.

    A UTA account has one margin pool across every product line: `market_id` selects
    the margin mode configured for that contract, `None` reports the pool as `cross`.
    A Classic account reports no margin requirement figures at all, so it raises
    `NotImplementedError`.
    """
    if self.product != PERP:
      raise NotImplementedError(
        'Bitget USDC and coin futures support public market data only.'
      )
    if market_id is not None:
      market = await self.market(market_id)
      return await market.perp_collateral(ttl=ttl)
    if await self.is_uta():
      return await uta_perp_collateral(self)
    raise not_supported_classic_collateral()
