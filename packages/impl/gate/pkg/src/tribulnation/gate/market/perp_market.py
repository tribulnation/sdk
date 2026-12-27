"""USDT perpetuals."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import (
  AsyncIterable,
  AsyncIterator,
  Awaitable,
  Callable,
  Literal,
  Sequence,
)
from typed_gate.futures.schemas import Contract
from tribulnation.sdk.core import PaginatedResponse
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  FundingPayment,
  FundingRate,
  NextFunding,
  PerpCollateral,
  PerpMarket,
  PerpPosition,
  Rules,
  Settings,
)

from tribulnation.gate.core import wrap_exceptions
from .impl import parse
from .impl.market import GateTradingMarket, check_levels, needs_account
from .impl.mixin import LISTING_TTL
from .impl.rules import perp_rules
from .impl.streams import merged_books

BOOK_LEVELS = 300
"""The most levels per side of `depth`."""


@dataclass(frozen=True, kw_only=True)
class GatePerpMarket(GateTradingMarket, PerpMarket):
  """A perpetual settled in USDT. Its sizes are in base units, never in contracts."""

  CANDLES_PAGE = 2000

  size: Decimal
  """Base units per contract."""

  @property
  def exchange_id(self) -> Literal['perp']:
    """`perp`."""
    return 'perp'

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Fetch the contract's rules, reused for an hour unless `refetch`.

    Gate refuses a price too far from the mark: `rel_min_price` and `rel_max_price`.

    Raises:
      ValueError: Gate no longer lists it.
    """
    contracts = await self.contracts(ttl=None if refetch else LISTING_TTL)
    if self.symbol not in contracts:
      raise ValueError(f'Unknown Gate contract: {self.symbol}')
    return perp_rules(contracts[self.symbol])

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Fetch the order book, at most 300 levels per side, which is also the default.

    `depth_stream` has 400.
    """
    check_levels(levels)
    limit = min(levels or BOOK_LEVELS, BOOK_LEVELS)
    row = await self.call_gate(
      lambda: self.client.futures.order_book(
        contract=self.symbol, settle='usdt', limit=limit
      )
    )
    return parse.book(
      bids=[(level['p'], level['s']) for level in row['bids']],
      asks=[(level['p'], level['s']) for level in row['asks']],
      time=row['current'],
      size=self.size,
    )

  @wrap_exceptions
  async def open_book(
    self,
  ) -> tuple[AsyncIterable[Book], Callable[[], Awaitable[object]]]:
    """Open the contract's channel of books."""
    stream = await self.client.streams.futures.obu(
      self.symbol, level=400, settle='usdt'
    )
    return merged_books(stream, self.size), stream.unsubscribe

  async def candle_page(
    self, interval: CandleInterval, *, start: datetime, end: datetime
  ) -> Sequence[Candle]:
    """The contract's candles between two times."""
    rows = await self.call_gate(
      lambda: self.client.futures.candlesticks(
        self.symbol, settle='usdt', interval=interval, from_=start, to=end
      )
    )
    return [parse.perp_candle(row, self.size) for row in rows]

  async def contract(self, *, ttl: timedelta | None = None) -> Contract:
    """The contract alone, with its prices and funding."""
    return await self.cache.reads.read(
      ('contract', self.symbol),
      lambda: self.call_gate(
        lambda: self.client.futures.contract(contract=self.symbol, settle='usdt')
      ),
      ttl=ttl,
    )

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """Fetch the index price."""
    return (await self.contract())['index_price']

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """Fetch the predicted rate of the next settlement; longs pay when it is positive."""
    return parse.next_funding(await self.contract(ttl=ttl))

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Fetch the rates charged within `[start, end]`, newest first.

    Gate keeps years of them, 90 per request.

    Raises:
      ValueError: A bound has no timezone.
    """
    for bound in (start, end):
      if bound is not None and bound.utcoffset() is None:
        raise ValueError('Funding bounds must be timezone-aware')
    return PaginatedResponse(self.funding_pages(start, end))

  async def funding_pages(
    self, start: datetime | None, end: datetime | None
  ) -> AsyncIterator[Sequence[FundingRate]]:
    """The pages back from `end` until `start`, which is not sent: Gate refuses one older
    than 180 days, and serves the same rates without it. Its own end is exclusive."""
    to = None if end is None else end + timedelta(seconds=1)
    pages = self.client.futures.funding_rate_history_paged(
      self.symbol, settle='usdt', to=to
    )
    async for page in pages.via(self.call_gate):
      kept = [row for row in page if start is None or row['t'] >= start]
      if kept:
        yield [FundingRate(rate=row['r'], time=row['t']) for row in kept]
      if len(kept) < len(page):
        break

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Not implemented yet."""
    return needs_account('funding_payments')

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """Not implemented yet."""
    return needs_account('perp_position')

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Not implemented yet."""
    return needs_account('perp_collateral')
