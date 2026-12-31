"""The live books and the account's fills, one upstream each."""

from contextlib import asynccontextmanager
from decimal import Decimal

from typing_extensions import AsyncGenerator, AsyncIterable, AsyncIterator, TypeVar
from typed_okx.streams.market.books import BooksMessage
from typed_okx.streams.trade.orders import OrdersMessage, OrderUpdate
from tribulnation.sdk.core import NetworkError, OverflowPolicy, Subscription
from tribulnation.sdk.market import Book, Trade, detached_books

from tribulnation.okx.core import wrap_exceptions
from . import parse
from .mixin import BookChannel, OkxMarketBase

T = TypeVar('T')

FILLS_REMEMBERED = 10_000
"""How many of the last fills are compared to drop a repeated one."""


async def merged_books(
  messages: AsyncIterable[BooksMessage], size: Decimal
) -> AsyncIterator[Book]:
  """The whole book after each message: a snapshot replaces it, an update changes it.

  Args:
    size: Base units per unit of OKX's sizes.

  Raises:
    NetworkError: An update does not follow the previous message, so one was lost.
  """
  current = Book()
  last: int | None = None
  async for message in messages:
    for row in message['data']:
      levels = parse.book(bids=row['bids'], asks=row['asks'], time=row['ts'], size=size)
      if message.get('action') == 'snapshot':
        current = levels
      elif last is not None and row.get('prevSeqId') == last:
        current.update(levels)
      else:
        raise NetworkError(
          f'OKX book of {message["arg"]["instId"]} out of sequence: an update follows '
          f'{row.get("prevSeqId")}, and the last message was {last}'
        )
      last = row['seqId']
      yield current.frozen()


async def quotes(
  messages: AsyncIterable[BooksMessage], size: Decimal
) -> AsyncIterator[Book]:
  """The book of one level after each message: none depends on the previous one.

  Args:
    size: Base units per unit of OKX's sizes.
  """
  async for message in messages:
    for row in message['data']:
      yield parse.book(bids=row['bids'], asks=row['asks'], time=row['ts'], size=size)


async def fill_events(
  messages: AsyncIterable[OrdersMessage],
) -> AsyncIterator[OrderUpdate]:
  """The order events that report a fill, each fill once: OKX can repeat a message."""
  seen: dict[tuple[str, str], None] = {}
  async for message in messages:
    for row in message['data']:
      key = (row['instId'], row['tradeId'])
      if parse.is_fill(row) and key not in seen:
        seen[key] = None
        if len(seen) > FILLS_REMEMBERED:
          del seen[next(iter(seen))]
        yield row


@wrap_exceptions
async def translated(stream: AsyncIterable[T]) -> AsyncIterator[T]:
  """The same stream, raising the SDK's errors."""
  async for item in stream:
    yield item


def books(market: OkxMarketBase, channel: BookChannel) -> Subscription[Book]:
  """The market's one subscription to a channel: the client refuses a second one."""
  key = (market.market_id, channel)
  subscription = market.cache.books.get(key)
  if subscription is None:

    @wrap_exceptions
    async def subscribe():
      """Open the channel, and maintain the book once for every reader."""
      stream = await market.client.streams.market.books(
        channel, inst_id=market.market_id
      )
      read = quotes if channel == 'bbo-tbt' else merged_books
      return translated(read(stream, market.instrument.size)), stream.unsubscribe

    subscription = Subscription[Book].of(subscribe)
    market.cache.books[key] = subscription
  return subscription


def fills(market: OkxMarketBase) -> Subscription[OrderUpdate]:
  """The account's one subscription to its fills, of every instrument."""
  if market.cache.orders is None:

    @wrap_exceptions
    async def subscribe():
      """Open the order channel: the channel of fills needs a VIP tier."""
      stream = await market.client.streams.trade.orders('ANY')
      return translated(fill_events(stream)), stream.unsubscribe

    market.cache.orders = Subscription[OrderUpdate].of(subscribe)
  return market.cache.orders


@asynccontextmanager
async def depth_stream(
  market: OkxMarketBase,
  *,
  levels: int | None,
  queue_size: int,
  overflow: OverflowPolicy,
) -> AsyncGenerator[AsyncIterable[Book]]:
  """Subscribe to the market's book, trimmed to `levels` for this reader."""
  async with books(market, 'bbo-tbt' if levels == 1 else 'books').subscribe(
    queue_size=queue_size, overflow=overflow
  ) as stream:
    yield detached_books(stream, levels)


@asynccontextmanager
async def trades_stream(
  market: OkxMarketBase, *, queue_size: int, overflow: OverflowPolicy
) -> AsyncGenerator[AsyncIterable[Trade]]:
  """Subscribe to the account's fills on this market."""
  async with fills(market).subscribe(
    queue_size=queue_size, overflow=overflow
  ) as stream:

    async def own() -> AsyncIterator[Trade]:
      """This market's part of the account's fills."""
      async for row in stream:
        if row['instId'] == market.market_id:
          yield parse.event_trade(row, market.instrument.size)

    yield own()
