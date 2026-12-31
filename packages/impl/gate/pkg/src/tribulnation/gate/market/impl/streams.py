"""The live books, one upstream per market and channel, and the account's fills, one per
exchange."""

from decimal import Decimal

from typing_extensions import AsyncIterable, AsyncIterator, Awaitable, Callable, TypeVar
from typed_core.validation import validator
from typed_gate.streams.futures.obu import ObuMessage as PerpBookMessage
from typed_gate.streams.futures.usertrades import UsertradesMessage as PerpFillsMessage
from typed_gate.streams.spot.obu import ObuMessage as SpotBookMessage
from typed_gate.streams.spot.usertrades import UsertradesMessage as SpotFillsMessage
from tribulnation.sdk.core import NetworkError, Subscription
from tribulnation.sdk.market import Book

from tribulnation.gate.core import wrap_exceptions
from . import parse

T = TypeVar('T')

QUOTE = validator(parse.QuoteMessage)
"""Checks a best bid and ask, since the client's own check rejects the empty strings of an
empty side."""
FILLS_REMEMBERED = 10_000
"""How many of the last fills are compared to drop a repeated one."""


def shared(
  open: Callable[
    [], Awaitable[tuple[AsyncIterable[T], Callable[[], Awaitable[object]]]]
  ],
  what: str,
) -> Subscription[T]:
  """One upstream for every reader: the client refuses a second one.

  Joining it raises a `NetworkError` while it is still closing after its last reader left.

  Args:
    open: Opens the channel: the stream, and what closes it.
    what: What it streams, for the error.
  """

  async def subscribe():
    """Open it, with an error of the SDK."""
    try:
      return await open()
    except RuntimeError as exc:
      raise NetworkError(
        f'The previous subscription to {what} is still closing'
      ) from exc

  return Subscription[T].of(subscribe)


@wrap_exceptions
async def merged_books(
  messages: AsyncIterable[SpotBookMessage | PerpBookMessage], size: Decimal
) -> AsyncIterator[Book]:
  """The whole book after each message: a full one replaces it, another changes it.

  Updates before the first full one are left over from a subscription that just ended.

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
    elif last is None:
      continue
    elif row.get('U') == last + 1:
      current.update(levels)
    else:
      raise NetworkError(
        f'Gate book {row["s"]} out of sequence: an update starts at {row.get("U")}, and '
        f'the last message ended at {last}'
      )
    last = row['u']
    yield current.frozen()


@wrap_exceptions
async def quotes(messages: AsyncIterable[object], size: Decimal) -> AsyncIterator[Book]:
  """The book of one level after each message: none depends on the previous one.

  Args:
    messages: Gate's messages, not validated by the client.
    size: Base units per unit of Gate's sizes.
  """
  async for message in messages:
    yield parse.quote(QUOTE.python(message)['result'], size)


async def spot_fills(
  messages: AsyncIterable[SpotFillsMessage],
) -> AsyncIterator[parse.Fill]:
  """The fills on pairs."""
  async for message in messages:
    for row in message['result']:
      yield parse.spot_fill(row)


async def perp_fills(
  messages: AsyncIterable[PerpFillsMessage],
) -> AsyncIterator[parse.Fill]:
  """The fills on contracts."""
  async for message in messages:
    for row in message['result']:
      yield parse.perp_fill(row, id=row.get('id'), time=row.get('create_time_ms'))


@wrap_exceptions
async def once(fills: AsyncIterable[parse.Fill]) -> AsyncIterator[parse.Fill]:
  """Each fill once: Gate does not say that it never repeats one."""
  seen: dict[tuple[str, str | None, str | None], None] = {}
  async for fill in fills:
    if fill.key not in seen:
      seen[fill.key] = None
      if len(seen) > FILLS_REMEMBERED:
        del seen[next(iter(seen))]
      yield fill
