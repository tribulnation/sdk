"""The perpetual exchange."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import asyncio

from typing_extensions import (
  AsyncIterator,
  Collection,
  Literal,
  Mapping,
  Sequence,
  overload,
)
from typed_okx.schemas import FundingRate, IndexTicker, OpenInterest
from typed_okx.schemas import Ticker as TickerRow
from tribulnation.sdk.core import SDK, PaginatedResponse
from tribulnation.sdk.market import (
  ExchangeFundingPayment,
  ExchangeTrade,
  FundingPayment,
  PerpExchange,
  PerpStats,
  Settings,
  Ticker,
  Trade,
)

from tribulnation.okx.core import number
from .impl import history, parse
from .impl.instruments import scaled
from .impl.mixin import VenueMixin
from .perp_market import OkxPerpMarket

TYPES: tuple[Literal['SWAP', 'FUTURES'], ...] = ('SWAP', 'FUTURES')
"""OKX's types of the contracts listed here: swaps, and X-Perps."""


@dataclass(frozen=True, kw_only=True)
class OkxPerpExchange(VenueMixin, PerpExchange):
  """The linear swaps and the X-Perps that OKX lists. An account may not trade all."""

  @property
  def exchange_id(self) -> Literal['perp']:
    """`perp`."""
    return 'perp'

  async def markets(self) -> Sequence[str]:
    """List the linear swaps, then the X-Perps."""
    return list((await self.listing('perp')).instruments)

  async def market(self, market_id: str, /) -> OkxPerpMarket:
    """Open a contract.

    Raises:
      ValueError: OKX does not list it, or it is not served; the error says why.
    """
    return OkxPerpMarket(
      client=self.client,
      demo=self.demo,
      cache=self.cache,
      instrument=(await self.listing('perp')).get(market_id),
    )

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Fetch the tickers of the contracts, in one request per type.

    OKX does not send their volume in the quote currency.
    """
    if markets is not None and not markets:
      return {}
    listed = (await self.listing('perp')).instruments

    async def fetch() -> Sequence[TickerRow]:
      """The tickers of both types."""
      swaps, futures = await asyncio.gather(
        self.call_okx(lambda: self.client.market.tickers('SWAP')),
        self.call_okx(lambda: self.client.market.tickers('FUTURES')),
      )
      return [*swaps, *futures]

    rows = await self.cache.reads.read(('tickers', 'perp'), fetch, ttl=ttl)
    return {
      row['instId']: parse.ticker(row, listed[row['instId']])
      for row in rows
      if row['instId'] in listed and (markets is None or row['instId'] in markets)
    }

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Fetch index, mark, funding and open interest, in seven requests for any number.

    A contract whose index OKX does not send is left out.

    Raises:
      RateLimited: OKX refused a request. Its EEA site often refuses the one for the funding
        of all contracts, however rarely it is sent: try again. A call for one market asks
        for the funding of that market only.
    """
    public, reads = self.client.public, self.cache.reads
    listed = (await self.listing('perp')).instruments
    wanted = set(listed) if markets is None else listed.keys() & markets
    if not wanted:
      return {}
    contract = next(iter(wanted)) if len(wanted) == 1 else 'ANY'

    async def fetch_indexes() -> Mapping[str, IndexTicker]:
      """Every index in USD and in USDT, by ID."""
      dollar, tether = await asyncio.gather(
        self.call_okx(lambda: public.index_tickers('USD')),
        self.call_okx(lambda: public.index_tickers('USDT')),
      )
      return {row['instId']: row for row in (*dollar, *tether)}

    async def fetch_funding() -> Mapping[str, FundingRate]:
      """The funding of the only contract wanted, or of every contract, by ID."""
      rows = await self.call_okx(lambda: public.funding_rate(contract))
      return {row['instId']: row for row in rows}

    async def fetch_open_interest() -> Mapping[str, OpenInterest]:
      """The open interest of both types, by ID."""
      swaps, futures = await asyncio.gather(
        self.call_okx(lambda: public.open_interest('SWAP')),
        self.call_okx(lambda: public.open_interest('FUTURES')),
      )
      return {row['instId']: row for row in (*swaps, *futures)}

    indexes, swaps, futures, funding, interest = await asyncio.gather(
      reads.read('indexes', fetch_indexes, ttl=ttl),
      self.mark_prices('SWAP', ttl=ttl),
      self.mark_prices('FUTURES', ttl=ttl),
      reads.read(('funding_rates', contract), fetch_funding, ttl=ttl),
      reads.read('open_interest', fetch_open_interest, ttl=ttl),
    )
    marks = {**swaps, **futures}
    stats: dict[str, PerpStats] = {}
    for id, instrument in listed.items():
      index = indexes.get(instrument.row['uly'])
      if id in wanted and index and index['idxPx'] != '':
        rate, open_interest = funding.get(id), interest.get(id)
        stats[id] = PerpStats(
          index=index['idxPx'],
          mark=marks.get(id),
          funding=number(rate['fundingRate']) if rate else None,
          next_funding_time=(rate['fundingTime'] or None) if rate else None,
          funding_interval=parse.funding_interval(rate) if rate else None,
          open_interest=scaled(open_interest['oi'], instrument.size)
          if open_interest
          else None,
        )
    return stats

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
    """Fetch the account's fills on one contract, or on all that `markets` lists.

    Fills of delisted contracts, and of those not served here (inverse, dated and
    pre-market ones), are left out.
    See `OkxPerpMarket.trades_history`.
    """
    if market_id is not None:
      market = await self.market(market_id)
      async for page in market.trades_history(start, end):
        yield page
    else:
      history.check_bounds(start, end)
      listed = (await self.listing('perp')).instruments
      for kind in TYPES:
        async for page in history.own_fills(self, kind, start, end):
          trades = [
            parse.exchange_trade(row, listed[row['instId']].size)
            for row in page
            if row['instId'] in listed
          ]
          if trades:
            yield trades

  @overload
  def funding_payments(
    self, market_id: None, /, start: datetime, end: datetime
  ) -> PaginatedResponse[ExchangeFundingPayment]: ...

  @overload
  def funding_payments(
    self, market_id: str, /, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]: ...

  @SDK.method
  @PaginatedResponse.lift
  async def funding_payments(
    self, market_id: str | None, /, start: datetime, end: datetime
  ) -> AsyncIterator[Sequence[FundingPayment]]:
    """Fetch the account's funding on one contract, or on every linear one, delisted ones
    too.

    See `OkxPerpMarket.funding_payments`.
    """
    if market_id is not None:
      market = await self.market(market_id)
      async for page in market.funding_payments(start, end):
        yield page
    else:
      history.check_bounds(start, end)
      for kind in TYPES:
        async for page in history.funding_bills(self, kind, start, end):
          yield [
            ExchangeFundingPayment(
              amount=parse.funding_amount(row), time=row['ts'], market_id=row['instId']
            )
            for row in page
          ]
