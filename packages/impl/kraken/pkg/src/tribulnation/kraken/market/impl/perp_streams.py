"""The derivatives channels of Kraken's unified WebSocket as SDK values: whole books and own
fills."""

from decimal import Decimal
from typing_extensions import AsyncIterable, AsyncIterator, Sequence
from zlib import crc32

from tribulnation.sdk.core import NetworkError
from tribulnation.sdk.market import Book, Trade

from typed_kraken.futures_streams.market_data.book import BookMessage
from typed_kraken.futures_streams.private.executions import ExecutionsMessage
from typed_kraken.schemas import FuturesBookLevel, FuturesExecutionTradeEvent

from .depth import BookDepth


def entries(levels: Sequence[FuturesBookLevel]) -> list[Book.Entry]:
  """One side of a push."""
  return [Book.Entry(level['price'], level['qty']) for level in levels]


def digits(number: Decimal) -> str:
  """A number as the checksum reads it: without the dot and the leading zeros."""
  return f'{number:f}'.replace('.', '').lstrip('0')


def checksum(book: Book) -> int:
  """Kraken's checksum of a book: over its 10 best asks, then its 10 best bids."""
  top = [*book.asks[:10], *book.bids[:10]]
  return crc32(''.join(digits(e.price) + digits(e.qty) for e in top).encode())


async def fold_perp_books(
  messages: AsyncIterable[BookMessage], depth: BookDepth
) -> AsyncIterator[Book]:
  """Fold the `book` channel's snapshot and updates into whole books.

  As on Spot (see `fold_books`), a level that better ones push out of the subscribed depth
  is not removed, so the book is cut after each update. Updates before the snapshot are
  skipped: after reopening a book, those of the previous subscription can still be on their
  way. Each yielded book is `Book.frozen`.

  Raises:
    NetworkError: The book differs from Kraken's checksum, so an update was lost. Pushes
      have no sequence numbers. Subscribers reconnect and start from a fresh snapshot.
  """
  book: Book | None = None
  async for message in messages:
    for data in message['data']:
      levels = Book(
        bids=entries(data['bids']), asks=entries(data['asks']), time=data['timestamp']
      )
      if message['type'] == 'snapshot':
        book = levels
      elif book is None:
        continue
      else:
        book.update(levels)
        book = book.limit(depth)
      if (book.asks or book.bids) and checksum(book) != data['checksum']:
        raise NetworkError(f'Kraken book {data["symbol"]} differs from its checksum')
      yield book.frozen()


async def perp_fills(
  messages: AsyncIterable[ExecutionsMessage],
) -> AsyncIterator[FuturesExecutionTradeEvent]:
  """The fills among the pushes of the `executions` channel."""
  async for message in messages:
    for event in message.get('data', []):
      if event['exec_type'] == 'trade':
        yield event


def parse_execution(event: FuturesExecutionTradeEvent) -> Trade:
  """An own fill, its fee included."""
  fee = None
  if fees := event.get('fees'):
    fee = Trade.Fee(amount=fees[0]['qty'], asset=fees[0]['asset'])
  return Trade(
    id=event['exec_id'],
    order_id=event['order_id'],
    client_order_id=event.get('cl_ord_id'),
    price=event['last_price'],
    qty=event['last_qty'] if event['side'] == 'buy' else -event['last_qty'],
    time=event['timestamp'],
    maker=event['liquidity_ind'] == 'm',
    fee=fee,
    details=event,
  )
