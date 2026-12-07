"""Native discovery, ticker selection and public perpetual statistics."""

from datetime import timedelta
from dataclasses import dataclass
from decimal import Decimal
from typing_extensions import Collection, Mapping, Sequence

from typed_kucoin.futures.all_tickers import FuturesTickerList
from typed_kucoin.schemas import FuturesContract
from typed_kucoin.spot.all_tickers import AllSpotTickers
from tribulnation.sdk.market import (
  Balance,
  PerpCollateral,
  PerpExchange,
  PerpStats,
  Settings,
  SpotExchange as SDKSpotExchange,
  Ticker,
)
from .account import cross_collateral, spot_balance
from .common import Public
from .perp import POOL_CURRENCY, LinearPerpMarket
from .spot import SpotMarket
from .uta import UtaPerpMarket, UtaSpotMarket
from . import unified

SPOT_TICKERS = 'spot_tickers'
"""`SharedReads` key of the bulk spot ticker snapshot."""
PERP_TICKERS = 'perp_tickers'
"""`SharedReads` key of the bulk futures ticker snapshot."""
PERP_CONTRACTS = 'perp_contracts'
"""`SharedReads` key of the bulk contract refetch behind perpetual volumes and stats."""


def positive_price(value: Decimal | None) -> Decimal | None:
  """Preserve absent prices and normalize nonpositive quotes to an empty side."""
  return value if value is not None and value > 0 else None


@dataclass(frozen=True, kw_only=True)
class SpotExchange(Public, SDKSpotExchange):
  """Classic spot pairs, trading from the spot `trade` account."""

  @property
  def exchange_id(self) -> str:
    """The Catalogue spot exchange ID."""
    return 'spot'

  async def markets(self) -> Sequence[str]:
    """Discover enabled native symbols."""
    return [
      s for s, row in (await self.shared.spot_symbols()).items() if row['enableTrading']
    ]

  async def balance(self, asset: str, /, *, ttl: timedelta | None = None) -> Balance:
    """One asset of the spot `trade` account; zero when it holds none."""
    return spot_balance(await self.shared.spot_accounts(ttl=ttl), asset)

  async def market(self, market_id: str, /) -> SpotMarket:
    """Reject unknown IDs before constructing a market object."""
    if market_id not in await self.shared.spot_symbols():
      raise ValueError(f'Unknown KuCoin spot market: {market_id}')
    return SpotMarket(shared=self.shared, symbol=market_id)

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Return native bid/ask prices and sizes for the requested active universe."""
    if markets is not None and not markets:
      return {}
    selected = set(await self.markets())
    if markets is not None:
      selected.intersection_update(markets)
    rows = await self.all_tickers(ttl=ttl)
    return {
      r['symbol']: Ticker(
        last=positive_price(r['last']),
        bid=positive_price(r['buy']),
        ask=positive_price(r['sell']),
        bid_qty=r['bestBidSize'] if positive_price(r['buy']) is not None else None,
        ask_qty=r['bestAskSize'] if positive_price(r['sell']) is not None else None,
        base_volume_24h=r['vol'],
        quote_volume_24h=r['volValue'],
      )
      for r in rows['ticker']
      if r['symbol'] in selected
    }

  async def all_tickers(self, *, ttl: timedelta | None) -> AllSpotTickers:
    """Every spot ticker, one request shared for `ttl` (`None` asks afresh)."""
    return await self.shared.reads.read(
      SPOT_TICKERS,
      lambda: self.shared.call(self.shared.client.spot.all_tickers),
      ttl=ttl,
    )


@dataclass(frozen=True, kw_only=True)
class LinearPerpExchange(Public, PerpExchange):
  """Active linear perpetuals on KuCoin's Classic Futures API."""

  @property
  def exchange_id(self) -> str:
    """The explicit perpetual product identity for the Catalogue handoff."""
    return 'perp'

  async def markets(self) -> Sequence[str]:
    """Exclude dated and inverse contracts from discovery."""
    return list(await self.shared.perp_symbols())

  async def market(self, market_id: str, /) -> LinearPerpMarket:
    """Construct only a qualified linear perpetual, retaining its native ID."""
    row = (await self.shared.perp_symbols()).get(market_id)
    if row is None:
      raise ValueError(f'Unknown or unsupported KuCoin linear perpetual: {market_id}')
    return LinearPerpMarket(
      shared=self.shared,
      symbol=market_id,
      contract_multiplier=Decimal(str(row['multiplier'])),
    )

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Normalize top-of-book lots; the contract's 24h volume is already base units."""
    if markets is not None and not markets:
      return {}
    contracts = await self.contracts(ttl=ttl)
    rows = await self.all_tickers(ttl=ttl)
    result: dict[str, Ticker] = {}
    for r in rows:
      c = contracts.get(r['symbol'])
      if c is None or (markets is not None and r['symbol'] not in markets):
        continue
      multiplier = Decimal(str(c['multiplier']))
      result[r['symbol']] = Ticker(
        last=r['price'] if r['price'] > 0 else None,
        bid=r['bestBidPrice'] if r['bestBidPrice'] > 0 else None,
        ask=r['bestAskPrice'] if r['bestAskPrice'] > 0 else None,
        bid_qty=Decimal(r['bestBidSize']) * multiplier
        if r['bestBidPrice'] > 0
        else None,
        ask_qty=Decimal(r['bestAskSize']) * multiplier
        if r['bestAskPrice'] > 0
        else None,
        base_volume_24h=Decimal(str(c['volumeOf24h'])),
        quote_volume_24h=Decimal(str(c['turnoverOf24h'])),
      )
    return result

  async def contracts(self, *, ttl: timedelta | None) -> Mapping[str, FuturesContract]:
    """The linear perpetuals' contract rows, refetched in bulk unless a refetch started
    less than `ttl` ago (`None` always refetches). The refetch also refreshes the
    shared instrument cache."""
    return await self.shared.reads.read(
      PERP_CONTRACTS, lambda: self.shared.perp_symbols(refetch=True), ttl=ttl
    )

  async def all_tickers(self, *, ttl: timedelta | None) -> FuturesTickerList:
    """Every futures ticker, one request shared for `ttl` (`None` asks afresh)."""
    return await self.shared.reads.read(
      PERP_TICKERS,
      lambda: self.shared.call(self.shared.client.futures.all_tickers),
      ttl=ttl,
    )

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """The USDT futures pool (`<account_id>:perp`), or a market's bucket."""
    if market_id is not None:
      return await super().perp_collateral(market_id, ttl=ttl)
    else:
      account = await self.shared.futures_account(POOL_CURRENCY, ttl=ttl)
      return cross_collateral(account, await self.shared.positions(ttl=ttl))

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Return published index, mark and base-unit open interest; use next_funding for funding."""
    if markets is not None and not markets:
      return {}
    rows = await self.contracts(ttl=ttl)
    return {
      symbol: PerpStats(
        index=Decimal(str(c['indexPrice'])),
        mark=Decimal(str(c['markPrice'])),
        open_interest=Decimal(c['openInterest']) * Decimal(str(c['multiplier'])),
      )
      for symbol, c in rows.items()
      if markets is None or symbol in markets
    }


@dataclass(frozen=True, kw_only=True)
class UtaSpotExchange(SpotExchange):
  """Spot pairs of a Unified Trading Account: public data as Classic, account reads and
  orders through UTA."""

  async def balance(self, asset: str, /, *, ttl: timedelta | None = None) -> Balance:
    """One currency of the unified account; zero when it holds none."""
    return unified.balance(await self.shared.uta_balance(ttl=ttl), asset)

  async def market(self, market_id: str, /) -> UtaSpotMarket:
    """Reject unknown IDs before constructing a market object."""
    if market_id not in await self.shared.spot_symbols():
      raise ValueError(f'Unknown KuCoin spot market: {market_id}')
    return UtaSpotMarket(shared=self.shared, symbol=market_id)


@dataclass(frozen=True, kw_only=True)
class UtaPerpExchange(LinearPerpExchange):
  """Linear perpetuals of a Unified Trading Account, margined by its one pool."""

  async def market(self, market_id: str, /) -> UtaPerpMarket:
    """Construct only a qualified linear perpetual, retaining its native ID."""
    row = (await self.shared.perp_symbols()).get(market_id)
    if row is None:
      raise ValueError(f'Unknown or unsupported KuCoin linear perpetual: {market_id}')
    return UtaPerpMarket(
      shared=self.shared,
      symbol=market_id,
      contract_multiplier=Decimal(str(row['multiplier'])),
    )

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """The unified pool (`<account_id>:perp`), or a market's bucket."""
    if market_id is not None:
      return await super().perp_collateral(market_id, ttl=ttl)
    else:
      overview = await self.shared.uta_overview(ttl=ttl)
      return unified.unified_collateral(
        overview, await self.shared.uta_positions(ttl=ttl)
      )
