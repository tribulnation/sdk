"""Live order book and fill streams, shared by the spot and perpetual markets."""

from typing_extensions import AsyncGenerator, AsyncIterable, AsyncIterator
from contextlib import asynccontextmanager

from tribulnation.sdk.core import OverflowPolicy
from tribulnation.sdk.market import Book, Trade, detached_books

from .mixin import MarketMixin
from .parse import parse_classic_stream_fill, parse_uta_stream_fill


@asynccontextmanager
async def depth_stream(
  self: MarketMixin,
  *,
  levels: int | None = None,
  queue_size: int = 1,
  overflow: OverflowPolicy = 'latest',
) -> AsyncGenerator[AsyncIterable[Book]]:
  """Subscribe to this market's order book.

  `levels=1` reads Bitget's best bid and ask, up to 50 its 50 levels, sent every 20 ms, and
  more the full depth of up to 1000 levels, every 50 ms. Consumers of one symbol and channel
  share a subscription; `levels` trims each delivered book. It is 200 when omitted: copying
  all 1000 levels each time took most of a CPU core at 30 markets.
  """
  if levels == 1:
    depth = '1'
  elif levels is not None and levels <= 50:
    depth = '50'
  else:
    depth = ''
  async with self.subscribe_depth(
    depth=depth, queue_size=queue_size, overflow=overflow
  ) as stream:
    yield detached_books(stream, 200 if levels is None else levels)


@asynccontextmanager
async def trades_stream(
  self: MarketMixin,
  *,
  queue_size: int = 1000,
  overflow: OverflowPolicy = 'fail',
) -> AsyncGenerator[AsyncIterable[Trade]]:
  """Subscribe to this market's own fills.

  The private channel differs by account mode: Classic v2 subscribes per product line
  and symbol, UTA v3 serves the whole unified account on one channel that is narrowed
  to this market here.
  """
  if await self.market_uta():
    async with self.subscribe_uta_fills(
      queue_size=queue_size, overflow=overflow
    ) as stream:

      async def uta_trades() -> AsyncIterator[Trade]:
        async for fill in stream:
          # The REST twin of this row documents both casings of `category` as valid.
          if fill['category'].upper() == self.product and fill['symbol'] == self.symbol:
            yield parse_uta_stream_fill(fill)

      yield uta_trades()
  else:
    async with self.subscribe_classic_fills(
      queue_size=queue_size, overflow=overflow
    ) as stream:

      async def classic_trades() -> AsyncIterator[Trade]:
        async for fill in stream:
          if fill['symbol'] == self.symbol:
            yield parse_classic_stream_fill(fill)

      yield classic_trades()
