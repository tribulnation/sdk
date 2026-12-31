"""Live order book and fill streams, shared by the spot and linear markets."""

from typing_extensions import AsyncGenerator, AsyncIterable, AsyncIterator
from contextlib import asynccontextmanager

from tribulnation.sdk.core import OverflowPolicy
from tribulnation.sdk.market import Book, Trade, detached_books

from .mixin import MarketMixin
from .parse import parse_execution


@asynccontextmanager
async def depth_stream(
  self: MarketMixin,
  *,
  levels: int | None = None,
  queue_size: int = 1,
  overflow: OverflowPolicy = 'latest',
) -> AsyncGenerator[AsyncIterable[Book]]:
  """Subscribe to this market's order book.

  `levels=1` reads Bybit's faster 1-level feed, and more than 50 the slower 200-level one;
  any other `levels` trims the subscriber's copy of the 50-level one. Consumers of one
  symbol and feed share a single upstream subscription.
  """
  if levels == 1:
    depth = 1
  elif levels is not None and levels > 50:
    depth = 200
  else:
    depth = 50
  async with self.subscribe_depth(
    depth=depth, queue_size=queue_size, overflow=overflow
  ) as stream:
    yield detached_books(stream, levels)


@asynccontextmanager
async def trades_stream(
  self: MarketMixin,
  *,
  queue_size: int = 1000,
  overflow: OverflowPolicy = 'fail',
) -> AsyncGenerator[AsyncIterable[Trade]]:
  """Subscribe to this market's own fills.

  Bybit's private `execution` channel is account-wide and carries every category on
  one connection, so the shared subscription is narrowed to this market here.
  """
  async with self.subscribe_executions(
    queue_size=queue_size, overflow=overflow
  ) as stream:

    async def trades() -> AsyncIterator[Trade]:
      async for execution in stream:
        if (
          execution['category'] == self.category
          and execution['symbol'] == self.symbol
          and execution['execType'] == 'Trade'
        ):
          yield parse_execution(execution)

    yield trades()
