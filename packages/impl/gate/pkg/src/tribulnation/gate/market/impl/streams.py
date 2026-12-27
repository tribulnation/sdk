"""The live books, one upstream per market."""

from decimal import Decimal

from typing_extensions import AsyncIterable, AsyncIterator, TypeVar
from typed_gate.streams.futures.obu import ObuMessage as PerpBookMessage
from typed_gate.streams.spot.obu import ObuMessage as SpotBookMessage
from tribulnation.sdk.core import NetworkError
from tribulnation.sdk.market import Book

from tribulnation.gate.core import wrap_exceptions
from . import parse

T = TypeVar('T')


async def merged_books(
  messages: AsyncIterable[SpotBookMessage | PerpBookMessage], size: Decimal
) -> AsyncIterator[Book]:
  """The whole book after each message: a full one replaces it, another changes it.

  Args:
    size: Base units per unit of Gate's sizes.

  Raises:
    NetworkError: A message does not follow the previous one, so one was lost.
  """
  current = Book()
  last: int | None = None
  async for message in messages:
    row = message['result']
    levels = parse.book(
      bids=row.get('b', []), asks=row.get('a', []), time=row['t'], size=size
    )
    if row.get('full'):
      current = levels
    elif last is not None and row.get('U') == last + 1:
      current.update(levels)
    else:
      raise NetworkError(
        f'Gate book {row["s"]} out of sequence: an update starts at {row.get("U")}, and '
        f'the last message ended at {last}'
      )
    last = row['u']
    yield current.frozen()


@wrap_exceptions
async def translated(stream: AsyncIterable[T]) -> AsyncIterator[T]:
  """The same stream, raising the SDK's errors."""
  async for item in stream:
    yield item
