"""The virtual order book: what gTrade's price formula fills each size at.

A trade opens against a vault, at the oracle's price moved by the pair's fixed spread and
by two impacts that grow with the size:

- Volume: the pair's *depth bands* say how many USD move the price how far. What traded
  on that side in the last minutes moves it already.
- Skew: a trade on the side with more open interest worsens its price, and one on the
  other side improves it.

The fill price is an average over the size, so each level's price is the change in cost
over the change in quantity: `Book.market_buy_price` then gives the fill price back.

References:
  - [Building the virtual order book](https://docs.gains.trade/developer/integrators/guides/building-the-virtual-order-book.md)
"""

import asyncio
from bisect import bisect_left
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Context, Decimal

from typing_extensions import AsyncIterator, Literal, Mapping, Sequence
from typed_gtrade.backend.schemas import BackendTradingVariables
from typed_gtrade.trading.schemas import Market, Price
from tribulnation.sdk.core import MissingData, OverflowPolicy
from tribulnation.sdk.core.stream import SkippingView
from tribulnation.sdk.market import Book

from ..core import Shared, usdc_of, wrap_exceptions
from .account import TOKEN_SCALE
from .common import listed, market_id

VARIABLES_TTL = timedelta(seconds=10)
"""How old the bands, volume and open interest behind a book may be."""
ACTIVE = 0
"""The venue's state while it takes new positions: it can also be close-only or paused."""
MAX_NOTIONAL = Decimal(10_000_000)
"""The most a side holds, in USD. One with depth bands ends where they do, if sooner."""
SIZES = tuple(
  Decimal(step).scaleb(exponent)
  for exponent in range(1, 6)
  for step in ('10', '12.5', '16', '20', '25', '32', '40', '50', '63', '80')
)
"""The sizes where levels end, in USD: from 100 to 8 million, each about 1.26 times the
one before it."""
USD_SCALE = Decimal(10) ** 18
"""The venue's unit of traded volume."""
FACTOR_SCALE = Decimal(10) ** 10
"""The venue's unit of a pair's volume factor."""

trim = Context(prec=18).plus
"""Round to 18 digits, which drops what divisions leave in the last ones."""


@dataclass(frozen=True, kw_only=True)
class Band:
  """A range of size over which the price offset grows evenly."""

  start: Decimal
  """Where it starts, in USD."""
  end: Decimal
  offset: Decimal
  """The price offset at the start, as a fraction."""
  end_offset: Decimal
  area: Decimal
  """The offset added up over the bands before it."""


def unpack(slot1: int, slot2: int) -> list[int]:
  """The 30 numbers of 16 bits that two slots hold, after the first one's 32 bits."""
  return [slot1 >> (32 + 16 * i) & 0xFFFF for i in range(14)] + [
    slot2 >> (16 * i) & 0xFFFF for i in range(16)
  ]


def bands_of(slot1: int, slot2: int, offsets: Sequence[int]) -> list[Band]:
  """Decode one side's bands, none when the pair has no depth.

  Args:
    slot1: The side's whole depth in USD, then the first bands.
    slot2: The other bands. Each is where it ends, in 1/10,000 of the whole depth.
    offsets: The price offset at the end of each band, in millionths.
  """
  total = slot1 & 0xFFFFFFFF
  bands: list[Band] = []
  start = offset = area = Decimal(0)
  for share, millionths in zip(unpack(slot1, slot2), offsets):
    end, end_offset = Decimal(total * share) / 10_000, Decimal(millionths) / 1_000_000
    if end > start:
      bands.append(
        Band(start=start, end=end, offset=offset, end_offset=end_offset, area=area)
      )
      area += (offset + end_offset) / 2 * (end - start)
      start = end
    offset = end_offset
  return bands


def average_offset(bands: Sequence[Band], size: Decimal) -> Decimal:
  """The mean price offset over the first `size` USD, which the bands must hold."""
  if not size:
    return Decimal(0)
  band = bands[bisect_left(bands, size, key=lambda band: band.end)]
  within = size - band.start
  slope = (band.end_offset - band.offset) / (band.end - band.start)
  return (band.area + (band.offset + slope * within / 2) * within) / size


@dataclass(frozen=True, kw_only=True)
class Side:
  """What decides the price of a trade that opens on one side of a pair."""

  sign: Literal[1, -1]
  """`1` for a buy."""
  mark: Decimal
  half_spread: Decimal
  """What every fill pays, as a fraction."""
  bands: Sequence[Band]
  """Empty when volume does not move the price."""
  volume: Decimal
  """The recent volume that already moved the price, in USD."""
  skew: Decimal
  """Longs less shorts, in base units."""
  skew_depth: Decimal
  """How much skew moves the price, in base units; `0` when it does not."""

  def fill_price(self, notional: Decimal) -> Decimal:
    """The average price of a trade of `notional` USD."""
    impact = self.half_spread
    if self.bands:
      # The venue charges the middle of the offsets before and after the trade.
      before = average_offset(self.bands, self.volume)
      after = average_offset(self.bands, self.volume + notional)
      impact += (before + after) / 2
    price = self.mark * (1 + self.sign * impact)
    if self.skew_depth:
      skew = self.skew + self.sign * notional / price / 2
      # The venue's rate is a percentage.
      price += self.mark * skew / self.skew_depth / 200
    return price

  def level_ends(self) -> list[Decimal]:
    """The sizes where levels end, in USD: `SIZES`, and where a band ends."""
    if self.bands:
      ends = [band.end - self.volume for band in self.bands]
    elif self.skew_depth:
      ends = [MAX_NOTIONAL]
    else:
      return [MAX_NOTIONAL]
    last = min(ends[-1], MAX_NOTIONAL)
    return sorted({size for size in (*SIZES, *ends, last) if 0 < size <= last})

  def levels(self) -> list[Book.Entry]:
    """The side's levels, best first."""
    levels: list[Book.Entry] = []
    cost = qty = Decimal(0)
    for end in self.level_ends():
      total = end / self.fill_price(end)
      level = Book.Entry((end - cost) / (total - qty), total - qty)
      cost, qty = end, total
      # A later level cannot be better: they would trade places in the book.
      while levels and self.sign * (level.price - levels[-1].price) <= 0:
        better = levels.pop()
        filled = level.qty + better.qty
        level = Book.Entry((level.notional + better.notional) / filled, filled)
      levels.append(level)
    return [Book.Entry(trim(level.price), trim(level.qty)) for level in levels]


def book_of(
  row: Market, price: Price, variables: BackendTradingVariables, *, now: datetime
) -> Book:
  """The book of one market.

  Raises:
    ApiError: The venue answered without the USDC collateral.
  """
  pair, usdc = row['pairIndex'], usdc_of(variables['collaterals'])
  slots, mapping = (
    variables['pairInfos']['pairDepthBands'][pair],
    variables['depthBandsMapping'],
  )
  factors = variables['pairInfos']['pairFactors'][pair]
  interest = usdc['pairOis'][pair]['token']
  settings, windows = variables['oiWindowsSettings'], variables['oiWindows'][pair]
  offsets = unpack(mapping['slot1'], mapping['slot2'])
  window = (now - settings['startTs']) // timedelta(seconds=settings['windowsDuration'])
  recent = [
    windows[str(id)]
    for id in range(window - settings['windowsCount'] + 1, window + 1)
    if str(id) in windows
  ]
  # A factor of 0 stands for 1.
  factor = (factors['cumulativeFactor'] / FACTOR_SCALE or 1) / USD_SCALE

  def side(sign: Literal[1, -1], slot1: int, slot2: int, volume: int) -> Side:
    """One side, from its packed bands and its recent volume."""
    return Side(
      sign=sign,
      mark=price['mark'],
      half_spread=row['spreadRate'] / 2,
      bands=[] if factors['exemptOnOpen'] else bands_of(slot1, slot2, offsets),
      volume=volume * factor,
      skew=(interest['oiLongToken'] - interest['oiShortToken']) / TOKEN_SCALE,
      skew_depth=usdc['pairSkewDepths'][pair] / TOKEN_SCALE,
    )

  bought = sum(volume['oiLongUsd'] for volume in recent)
  sold = sum(volume['oiShortUsd'] for volume in recent)
  return Book(
    asks=side(1, slots['aboveSlot1'], slots['aboveSlot2'], bought).levels(),
    bids=side(-1, slots['belowSlot1'], slots['belowSlot2'], sold).levels(),
    time=price['updatedAt'],
  )


async def current_book(
  shared: Shared, symbol: str, prices: Mapping[str, Price], *, levels: int | None
) -> Book:
  """The book at these prices, empty while the market takes no new positions.

  Raises:
    MissingData: The venue has no mark price now.
  """
  row, variables = await asyncio.gather(
    shared.market(symbol), shared.variables(ttl=VARIABLES_TTL)
  )
  if not (listed(row) and row['isOpen'] and variables['tradingState'] == ACTIVE):
    return Book()
  price = prices.get(symbol)
  if price is None:
    id = market_id(symbol)
    raise MissingData(f'gTrade has no mark price for {id}', market_id=id, field='mark')
  book = book_of(row, price, variables, now=datetime.now(timezone.utc))
  return book if levels is None else book.limit(levels)


async def depth(shared: Shared, symbol: str, *, levels: int | None = None) -> Book:
  """The book now."""
  return await current_book(
    shared, symbol, await shared.prices(ttl=None), levels=levels
  )


@asynccontextmanager
async def depth_stream(
  shared: Shared,
  symbol: str,
  *,
  levels: int | None = None,
  queue_size: int = 1,
  overflow: OverflowPolicy = 'latest',
):
  """The book, each time it changes."""
  async with shared.price_updates.subscribe(
    queue_size=queue_size, overflow=overflow
  ) as updates:

    @wrap_exceptions
    async def books() -> AsyncIterator[Book]:
      """The book of each price update, without repeats."""
      last: Book | None = None
      async for prices in updates:
        book = await current_book(shared, symbol, prices, levels=levels)
        if book != last:
          last = book.copy()
          yield book

    yield SkippingView(books(), updates)
