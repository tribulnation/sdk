"""The one exchange: discovery and bulk snapshots."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
import asyncio

from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import (
  Book,
  PerpCollateral,
  PerpExchange,
  PerpStats,
  Settings,
  Ticker,
)
from tribulnation.sdk.market.exchange import ticker_from_book

from ..core import Listing
from . import account
from .common import Public
from .depth import book_of, is_fresh
from .markets import VariationalPerpMarket, next_funding


def ticker(row: Listing) -> Ticker:
  """The top of the indicative book, if its quotes are recent, and the 24h volume."""
  quotes = row.get('quotes')
  book = Book() if quotes is None or not is_fresh(quotes) else book_of(quotes)
  return replace(ticker_from_book(book), quote_volume_24h=row['volume_24h'])


@dataclass(frozen=True, kw_only=True)
class VariationalPerpExchange(Public, PerpExchange):
  """Every perpetual and swap: neither expires, and all settle in USDC."""

  @property
  def exchange_id(self) -> str:
    """Always `perp`."""
    return 'perp'

  async def markets(self) -> Sequence[str]:
    """Every listed market, those closed now included."""
    return list(await self.shared.listings(ttl=None))

  async def market(self, market_id: str, /) -> VariationalPerpMarket:
    """A market by symbol (`BTC-PERP`, `XAU-SWAP`).

    Raises:
      ValueError: Variational does not list it.
    """
    row = await self.shared.listing(market_id, ttl=timedelta(minutes=1))
    return VariationalPerpMarket(shared=self.shared, symbol=row['ticker'])

  async def selected(
    self, markets: Collection[str] | None, *, ttl: timedelta | None
  ) -> Sequence[Listing]:
    """The statistics of `markets`, or of every one when `None`.

    Raises:
      ValueError: Variational does not list one of them.
    """
    rows = await self.shared.listings(ttl=ttl)
    if markets is None:
      return list(rows.values())
    unknown = [id for id in markets if id not in rows]
    if unknown:
      raise ValueError(f'Variational has no market {unknown[0]!r}')
    return [rows[id] for id in markets]

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """The top of each indicative book (see `depth`), and 24h volume in USDC. A market
    without recent quotes has no bid or ask. The venue publishes no last price."""
    if markets is not None and not markets:
      return {}
    return {row['ticker']: ticker(row) for row in await self.selected(markets, ttl=ttl)}

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Index, mark and funding. Needs an API key, for the index price. Swaps have no
    funding here: longs and shorts pay different rates, and the SDK holds one.

    Reading every market leaves out those without an index price; naming one raises.
    When a price stops updating, the venue keeps giving the last one, without a sign here.
    The funding time can be a few minutes in the past (see `next_funding`).

    Raises:
      MissingData: A named market has no index price now.
    """
    if markets is not None and not markets:
      return {}
    rows, prices = await asyncio.gather(
      self.selected(markets, ttl=ttl), self.shared.prices(ttl=ttl)
    )
    stats: dict[str, PerpStats] = {}
    for row in rows:
      symbol = row['ticker']
      price = prices.get(symbol)
      index = price and price.get('index_price')
      if price is not None and index is not None:
        funding = next_funding(row)
        stats[symbol] = PerpStats(
          index=index,
          mark=price.get('mark_price'),
          funding=funding and funding.rate,
          next_funding_time=funding and funding.time,
          funding_interval=funding and funding.interval,
        )
      elif markets is not None:
        raise MissingData(
          f'Variational has no index price for {symbol}',
          market_id=symbol,
          field='index',
        )
    return stats

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """The account's cross pool, or the margin behind one market."""
    if market_id is None:
      return await account.cross_collateral(self.shared, ttl=ttl)
    return await super().perp_collateral(market_id, ttl=ttl)
