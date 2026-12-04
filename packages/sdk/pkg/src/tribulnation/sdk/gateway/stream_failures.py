"""Log gateway stream failures so one shared cause costs one traceback, not one per stream.

When a venue socket that carries many subscriptions drops, every stream on it fails at
once with an exception chained to the same object: the socket's stored close exception.
Formatting and writing a full traceback for each stream blocks the event loop for
every other venue served by the gateway. Here, the first failure of such a burst keeps
its traceback, the rest log one DEBUG line each, and one WARNING line sums them up when
the burst's window ends.

Only failures that share one root exception object and whose chains have the same
exception types are folded. Failures that each create their own exception, even with
the same type and message, are logged in full as before; so is a different error, such
as a bug in cleanup code, raised while handling the shared one.
"""

from dataclasses import dataclass, field
import asyncio
import logging

WINDOW = 2.0
"""Seconds after a burst's first failure during which its later failures are folded."""
MAX_BURSTS = 64
"""Most causes tracked at once; failures beyond it are logged in full."""
MAX_IDS = 10
"""Most stream ids a summary line lists."""


def chain(exc: BaseException) -> list[BaseException]:
  """The exceptions a traceback would print for `exc`, from `exc` to the innermost."""
  out = [exc]
  seen = {id(exc)}
  while True:
    if exc.__cause__ is not None:
      inner = exc.__cause__
    elif not exc.__suppress_context__:
      inner = exc.__context__
    else:
      inner = None
    if inner is None or id(inner) in seen:
      return out
    seen.add(id(inner))
    out.append(inner)
    exc = inner


def root_cause(exc: BaseException) -> BaseException:
  """The innermost exception of the chain a traceback would print for `exc`."""
  return chain(exc)[-1]


Key = tuple[int, tuple[type[BaseException], ...]]
"""A burst's key: `id` of the root, and the exception types of the chain down to it."""


@dataclass
class Burst:
  """Failures sharing one root cause inside one window."""

  root: BaseException
  """The shared innermost exception, held until the window ends so its `id` stays unique."""
  first_id: str
  """The stream whose failure was logged with its traceback."""
  outer: type[BaseException]
  """Type of the exceptions the streams failed with."""
  deadline: float
  """Event-loop time at which the window ends."""
  handle: asyncio.TimerHandle | None = None
  """Timer that logs the summary and forgets the burst."""
  count: int = 0
  """Later failures folded into this burst."""
  ids: list[str] = field(default_factory=list[str])
  """The first `MAX_IDS` folded stream ids."""


@dataclass
class StreamFailureLog:
  """Logs stream failures, folding those that share a root cause within a window.

  Failures fold when their `__cause__`/`__context__` chains end in the same exception
  object and have the same exception types: failures caused by one dropped socket share
  that object, while unrelated failures, even of the same type and message, do not, and
  a different error raised while handling the shared one has a different chain. State is
  at most `max_bursts` bursts, each released by a timer when its window ends.
  """

  log: logging.Logger
  window: float = WINDOW
  max_bursts: int = MAX_BURSTS
  bursts: dict[Key, Burst] = field(default_factory=dict[Key, Burst])
  """Open bursts, keyed by their root's `id` and their chain's types."""

  def failed(self, stream_id: str, exc: BaseException):
    """Log that stream `stream_id` failed with `exc`."""
    loop = asyncio.get_running_loop()
    now = loop.time()
    excs = chain(exc)
    root = excs[-1]
    key = (id(root), tuple(type(e) for e in excs))
    burst = self.bursts.get(key)
    if burst is not None and burst.root is root and now < burst.deadline:
      burst.count += 1
      if len(burst.ids) < MAX_IDS:
        burst.ids.append(stream_id)
      self.log.debug(
        'stream failed [%s], same cause as [%s]: %r', stream_id, burst.first_id, exc
      )
    else:
      if burst is not None:
        self.flush(key)
      self.log.error('stream failed [%s]', stream_id, exc_info=exc)
      if len(self.bursts) < self.max_bursts:
        burst = Burst(
          root=root,
          first_id=stream_id,
          outer=type(exc),
          deadline=now + self.window,
        )
        burst.handle = loop.call_at(burst.deadline, self.flush, key)
        self.bursts[key] = burst

  def flush(self, key: Key):
    """Forget burst `key`, logging a summary if it folded any failures."""
    burst = self.bursts.pop(key, None)
    if burst is not None:
      if burst.handle is not None:
        burst.handle.cancel()
      if burst.count:
        more = ', ...' if burst.count > len(burst.ids) else ''
        self.log.warning(
          '%d more streams failed with %s, same cause as [%s] (%s: %s) within %.1fs: %s%s',
          burst.count,
          burst.outer.__name__,
          burst.first_id,
          type(burst.root).__name__,
          burst.root,
          self.window,
          ', '.join(burst.ids),
          more,
        )

  def close(self):
    """Log every pending summary now and drop all state."""
    for key in list(self.bursts):
      self.flush(key)
