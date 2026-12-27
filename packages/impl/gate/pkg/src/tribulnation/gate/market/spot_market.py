"""Spot pairs."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from typing_extensions import Any, AsyncIterable, Awaitable, Callable, Literal, Sequence
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Settings,
  SpotBalances,
  SpotMarket,
  SpotRules,
)

from tribulnation.gate.core import wrap_exceptions
from .impl import parse
from .impl.market import GateTradingMarket, check_levels, needs_account
from .impl.mixin import LISTING_TTL
from .impl.rules import spot_rules
from .impl.streams import merged_books, translated

BOOK_LEVELS = 100
"""The most levels per side of `depth`. Gate sends up to 5000, but above 100 from a copy that
can be a minute old."""
UNIT = Decimal(1)
"""Spot sizes are in base units."""


@dataclass(frozen=True, kw_only=True)
class GateSpotMarket(GateTradingMarket, SpotMarket):
  """A pair."""

  CANDLES_PAGE = 1000

  @property
  def exchange_id(self) -> Literal['spot']:
    """`spot`."""
    return 'spot'

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """Fetch the pair's rules, reused for an hour unless `refetch`.

    Raises:
      ValueError: Gate no longer lists it.
    """
    pairs = await self.pairs(ttl=None if refetch else LISTING_TTL)
    if self.symbol not in pairs:
      raise ValueError(f'Unknown Gate pair: {self.symbol}')
    return spot_rules(pairs[self.symbol])

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Fetch the order book, at most 100 levels per side, which is also the default.

    `depth_stream` has 400.
    """
    check_levels(levels)
    limit = min(levels or BOOK_LEVELS, BOOK_LEVELS)
    row = await self.call_gate(
      lambda: self.client.spot.order_book(currency_pair=self.symbol, limit=limit)
    )
    return parse.book(
      bids=row['bids'], asks=row['asks'], time=row['current'], size=UNIT
    )

  @wrap_exceptions
  async def open_book(
    self,
  ) -> tuple[AsyncIterable[Book], Callable[[], Awaitable[Any]]]:
    """Open the pair's channel of books."""
    stream = await self.client.streams.spot.obu(self.symbol, level=400)
    return translated(merged_books(stream, UNIT)), stream.unsubscribe

  async def candle_page(
    self, interval: CandleInterval, *, start: datetime, end: datetime
  ) -> Sequence[Candle]:
    """The pair's candles between two times."""
    rows = await self.call_gate(
      lambda: self.client.spot.candlesticks(
        self.symbol, interval=interval, from_=start, to=end
      )
    )
    return [parse.spot_candle(row) for row in rows]

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """Not implemented yet."""
    return needs_account('balances')
