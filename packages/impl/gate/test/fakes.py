"""Fakes of the Gate client's reads and channels."""

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal

from typing_extensions import Any, AsyncIterator, Protocol, TypeVar
from typed_core.util.paging import PaginatedResponse
from tribulnation.sdk.market import Order


@dataclass
class Answers:
  """Fake of a request: gives `rows`, or what `rows` makes of the call, and records it. An
  exception is raised."""

  rows: Any
  calls: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
  """The parameters of each call, positional ones under `args`."""

  async def __call__(self, *args: Any, **params: Any) -> Any:
    """Answer one call."""
    self.calls.append({'args': args, **params})
    rows = self.rows(*args, **params) if callable(self.rows) else self.rows
    if isinstance(rows, Exception):
      raise rows
    return rows


@dataclass
class Paged:
  """Fake of a paged request: `pages` of rows, or what `pages` makes of the call."""

  pages: Any
  calls: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

  def __call__(self, *args: Any, **params: Any) -> PaginatedResponse[Any, int]:
    """Record the call and answer page by page."""
    self.calls.append({'args': args, **params})
    pages: Any = self.pages(*args, **params) if callable(self.pages) else self.pages

    async def next(state: int) -> tuple[Any, int | None]:
      """One page."""
      return pages[state], state + 1 if state + 1 < len(pages) else None

    return PaginatedResponse(0, next)


@dataclass
class Channel:
  """Fake of a WebSocket channel: each subscription gets the next of `messages`, and
  stays open after them."""

  messages: list[list[Any]]
  subscribed: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
  unsubscribed: int = 0

  async def __call__(self, *args: Any, **params: Any) -> Any:
    """Subscribe."""
    self.subscribed.append({'args': args, **params})
    messages = self.messages.pop(0)
    channel = self

    class Stream:
      """One subscription; an exception among the messages is raised."""

      async def __aiter__(self) -> AsyncIterator[Any]:
        for message in messages:
          await asyncio.sleep(0)
          if isinstance(message, Exception):
            raise message
          yield message
        await asyncio.Event().wait()

      async def unsubscribe(self):
        """Count it."""
        channel.unsubscribed += 1

    return Stream()


Fake = TypeVar('Fake', Answers, Paged, Channel)


class Api(Protocol):
  """Replaces a method of the client, by name, with a fake, which it returns."""

  def __call__(self, name: str, fake: Fake) -> Fake: ...


FUTURES: dict[str, Any] = {
  'margin_mode': 0,
  'position_mode': 'single',
  'available': Decimal(900),
  'cross_margin_balance': Decimal(1000),
  'cross_available': Decimal(700),
  'cross_initial_margin': Decimal(200),
  'cross_order_margin': Decimal(100),
  'cross_maintenance_margin': Decimal(50),
}
"""A classic futures account in one-way mode."""
POSITION: dict[str, Any] = {
  'contract': 'BTC_USDT',
  'size': Decimal(-5),
  'mode': 'single',
  'entry_price': Decimal(40000),
  'liq_price': Decimal(90000),
  'value': Decimal(2500),
  'margin': Decimal(250),
  'unrealised_pnl': Decimal(-50),
  'initial_margin': Decimal(125),
  'maintenance_margin': Decimal(20),
  'pos_margin_mode': 'cross',
  'leverage': Decimal(0),
  'lever': Decimal(20),
}
"""A short of 5 contracts in cross margin."""

ORDER: Order = {
  'type': 'LIMIT',
  'qty': '0.05',
  'price': '50000',
  'client_order_id': 't-mine',
}
REDUCE: Any = {'gate': {'reduce_only': True}}


def sent(orders: Answers) -> dict[str, Any]:
  """The only order sent."""
  [call] = orders.calls
  return call['args'][0]


def without(row: dict[str, Any], field: str) -> dict[str, Any]:
  """The row with one field left out."""
  return {key: value for key, value in row.items() if key != field}
