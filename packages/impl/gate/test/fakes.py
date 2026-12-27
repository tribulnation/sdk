"""Fakes of the Gate client's reads and channels."""

import asyncio
from dataclasses import dataclass, field

from typing_extensions import Any, AsyncIterator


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
