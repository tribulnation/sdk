"""OKX's trading and account endpoints without a network. Every request is recorded, and
replies are read as the client reads OKX's own."""

from dataclasses import dataclass, field
from datetime import datetime
import asyncio

import pytest
from typing_extensions import Any, AsyncIterator, Callable, Mapping, Sequence
from typed_core.validation import validator
from typed_okx import OKX
from typed_okx.core.envelope import unwrap
from typed_okx.trade.schemas import CanceledOrder, PlacedOrder

PLACED = validator(list[PlacedOrder])
CANCELED = validator(list[CanceledOrder])
Reply = Callable[[Sequence[Mapping[str, Any]]], dict[str, Any]]
"""Builds the envelope that answers some orders."""


def item(
  order: Mapping[str, Any], code: str = '0', message: str = ''
) -> dict[str, Any]:
  """One order's part of a reply."""
  return {
    'ordId': order.get('ordId') or (f'id-{order["clOrdId"]}' if code == '0' else ''),
    'clOrdId': order.get('clOrdId', ''),
    'tag': '',
    'ts': '1700000000000',
    'sCode': code,
    'sMsg': message,
    'subCode': '',
  }


def codes(*wanted: str) -> Reply:
  """Answers each order with its code, under the outer code that OKX gives them."""

  def reply(orders: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """`0` if all worked, `1` if none did, else `2`."""
    failed = [code != '0' for code in wanted]
    return {
      'code': '1' if all(failed) else '2' if any(failed) else '0',
      'msg': '',
      'data': [item(o, c, 'why') for o, c in zip(orders, wanted, strict=True)],
    }

  return reply


def accepted(orders: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
  """Accepts every order."""
  return codes(*['0'] * len(orders))(orders)


def refused_whole(code: str) -> Reply:
  """Refuses the request, without an answer for each order."""
  return lambda orders: {'code': code, 'msg': 'why', 'data': []}


@dataclass
class Trading:
  """An account in net mode: `replies` are used in turn, and then all is accepted."""

  config: dict[str, Any] = field(
    default_factory=lambda: {
      'acctLv': '2',
      'posMode': 'net_mode',
      'enableSpotBorrow': False,
    }
  )
  replies: list[Reply | Exception] = field(default_factory=list[Reply | Exception])
  placed: list[list[dict[str, Any]]] = field(default_factory=list[list[dict[str, Any]]])
  """The orders of each request."""
  deadlines: list[datetime | None] = field(default_factory=list[datetime | None])
  canceled: list[list[dict[str, Any]]] = field(
    default_factory=list[list[dict[str, Any]]]
  )
  """The cancels of each request."""
  config_reads: int = 0

  def answer(self, orders: Sequence[Mapping[str, Any]]) -> Any:
    """The next reply, unwrapped as the client does."""
    reply = self.replies.pop(0) if self.replies else accepted
    if isinstance(reply, Exception):
      raise reply
    envelope: Any = reply(orders)
    return unwrap(envelope)

  async def account_config(self) -> list[dict[str, Any]]:
    """The account's modes."""
    self.config_reads += 1
    return [self.config]

  async def place_order(
    self, order: dict[str, Any], *, exp_time: datetime | None = None
  ) -> list[PlacedOrder]:
    """One order."""
    self.placed.append([order])
    self.deadlines.append(exp_time)
    return PLACED.python(self.answer([order]))

  async def place_orders(
    self, orders: list[dict[str, Any]], *, exp_time: datetime | None = None
  ) -> list[PlacedOrder]:
    """Several orders."""
    self.placed.append(orders)
    self.deadlines.append(exp_time)
    return PLACED.python(self.answer(orders))

  async def cancel_order(self, order: dict[str, Any]) -> list[CanceledOrder]:
    """One cancel."""
    self.canceled.append([order])
    return CANCELED.python(self.answer([order]))

  async def cancel_orders(self, orders: list[dict[str, Any]]) -> list[CanceledOrder]:
    """Several cancels."""
    self.canceled.append(orders)
    return CANCELED.python(self.answer(orders))

  def install(self, client: OKX, monkeypatch: pytest.MonkeyPatch):
    """Answer the client's calls."""
    monkeypatch.setattr(client.account, 'config', self.account_config)
    for name in ('place_order', 'place_orders', 'cancel_order', 'cancel_orders'):
      monkeypatch.setattr(client.trade, name, getattr(self, name))


@dataclass
class Answers:
  """Fake of a read: gives `rows`, or what `rows` makes of the call, and records it."""

  rows: Any
  calls: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
  """The parameters of each call, positional ones under `args`."""

  async def __call__(self, *args: Any, **params: Any) -> Any:
    """Answer one call."""
    self.calls.append({'args': args, **params})
    return self.rows(*args, **params) if callable(self.rows) else self.rows


@dataclass
class Channel:
  """Fake of a WebSocket channel: each subscription gets the next of `messages`, and
  stays open after them."""

  messages: list[list[Any]]
  subscribed: list[Any] = field(default_factory=list[Any])
  unsubscribed: int = 0

  async def __call__(self, *args: Any, **params: Any) -> Any:
    """Subscribe."""
    self.subscribed.append((*args, *params.values()))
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
