"""Utilities for owning groups of asynchronous tasks and sharing reads between callers."""

from collections.abc import (
  AsyncGenerator,
  Awaitable,
  Callable,
  Generator,
  Hashable,
  Iterable,
)
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import asyncio
from typing_extensions import Any, TypeVar, cast

T = TypeVar('T')


@asynccontextmanager
async def managed_tasks(
  awaitables: Iterable[Awaitable[T]],
) -> AsyncGenerator[tuple[asyncio.Future[T], ...]]:
  """Own tasks and drain every task when leaving the context."""
  tasks = tuple(asyncio.ensure_future(awaitable) for awaitable in awaitables)
  try:
    yield tasks
  finally:
    for task in tasks:
      if not task.done():
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@dataclass
class ReadGroup:
  """Reads answered together, as parts of one snapshot; made by `grouped_reads`.

  Applies to the `SharedReads` reads made with the group's `ttl`. One made with another is
  the venue's own choice (e.g. a listing reused for an hour) and is left alone.
  """

  ttl: timedelta | None
  oldest: float
  """When the oldest request behind the group was sent, in loop time."""
  answered: float = float('-inf')
  """When the latest answer the group uses arrived, in loop time."""
  since: float = float('-inf')
  """Requests sent before this do not serve the group, unless it used them already."""
  used: dict[tuple[int, Hashable], asyncio.Future[Any]] = field(
    default_factory=dict[tuple[int, Hashable], asyncio.Future[Any]]
  )
  """The group's own requests, by `SharedReads` and key."""
  closed: bool = False
  """Whether the snapshot is made: a task started within it, and still running, reads on
  its own from then on."""

  @property
  def as_of(self) -> datetime:
    """When the oldest request behind the group was sent, by the local clock."""
    age = asyncio.get_running_loop().time() - self.oldest
    return datetime.now(timezone.utc) - timedelta(seconds=age)

  def in_order(self):
    """From here on, use only what the group used already or what was asked for after it
    arrived: later parts are never older than the earlier ones. If the group used nothing
    yet, what was read did not go through `SharedReads`, and it arrived just now."""
    self.since = self.answered if self.used else asyncio.get_running_loop().time()


READ_GROUP: ContextVar[ReadGroup | None] = ContextVar('READ_GROUP', default=None)
"""The group that the reads of this task belong to."""


@contextmanager
def grouped_reads(ttl: timedelta | None) -> Generator[ReadGroup]:
  """Make the reads within one group: each `SharedReads` key is asked for once, even with
  `ttl=None`, and the group knows how old its answers are."""
  group = ReadGroup(ttl=ttl, oldest=asyncio.get_running_loop().time())
  token = READ_GROUP.set(group)
  try:
    yield group
  finally:
    group.closed = True
    READ_GROUP.reset(token)


@dataclass
class SharedReads:
  """Reads that concurrent callers share, each answer reused as long as its caller allows.

  Each read states its `ttl`, how old an answer it accepts (ADR 0054):

  - A `timedelta` (`timedelta(0)` included) shares: an answer whose request started less
    than `ttl` ago is returned as is; otherwise the caller joins a request already in
    flight (single-flight), or starts one.
  - `None` asks afresh: it always starts a request, after the call, and neither returns
    a stored answer nor joins a request in flight, which may predate something the
    caller just saw (e.g. its own fill). Its answer is still stored and, while it is in
    flight, joined by later sharing callers.

  An answer is never older than its `ttl` plus its request's own latency. Callers with
  different `ttl`s share one key: each read judges the stored answer by its own. Only
  the latest request started for a key stores its answer, so a stored answer never
  goes back in time. Failures are not kept: the next caller asks again. A caller's
  cancellation never cancels the shared request, which still stores its answer.

  Meant for one client's account-wide reads (positions, balances, bulk snapshots) that
  many markets or tasks read back to back; never share one between accounts.
  """

  answers: dict[Hashable, tuple[float, Any]] = field(
    default_factory=dict[Hashable, tuple[float, Any]]
  )
  """Each key's last answer, with the loop time its request started."""
  inflight: dict[Hashable, tuple[float, asyncio.Future[Any]]] = field(
    default_factory=dict[Hashable, tuple[float, asyncio.Future[Any]]]
  )
  """Each key's latest request in flight: the loop time it was sent, and the future of when
  it arrived and its answer."""
  arrived: dict[Hashable, float] = field(default_factory=dict[Hashable, float])
  """When each stored answer arrived, in loop time."""

  async def read(
    self, key: Hashable, fetch: Callable[[], Awaitable[T]], *, ttl: timedelta | None
  ) -> T:
    """`fetch()`'s answer for `key`, no older than `ttl` allows.

    Args:
      key: What is read; callers reading the same thing must use equal keys.
      fetch: The request, called only when no stored answer or request in flight serves
        the read.
      ttl: How long ago the request of a reusable answer may have started; `timedelta(0)`
        reuses none, but joins a request in flight. `None` neither reuses nor joins:
        it always starts a request.
    """
    group = READ_GROUP.get()
    if group is None or group.closed or group.ttl != ttl:
      future, _ = self.latest(key, fetch, ttl=ttl)
      _, value = await asyncio.shield(future)
    else:
      future = group.used.get((id(self), key))
      if future is None or failed(future):
        future, sent = self.latest(key, fetch, ttl=ttl, since=group.since)
        group.used[id(self), key] = future
        group.oldest = min(group.oldest, sent)
      arrived, value = await asyncio.shield(future)
      group.answered = max(group.answered, arrived)
    return cast(T, value)

  def latest(
    self,
    key: Hashable,
    fetch: Callable[[], Awaitable[Any]],
    *,
    ttl: timedelta | None,
    since: float = float('-inf'),
  ) -> tuple[asyncio.Future[tuple[float, Any]], float]:
    """The request that serves a read, stored, in flight or new, and when it was sent.

    Args:
      since: No request sent before this, in loop time, is reused or joined.
    """
    loop = asyncio.get_running_loop()
    now = loop.time()
    if ttl is not None:
      answer = self.answers.get(key)
      if (
        answer is not None
        and now - answer[0] < ttl.total_seconds()
        and answer[0] >= since
      ):
        stored = loop.create_future()
        stored.set_result((self.arrived.get(key, now), answer[1]))
        return stored, answer[0]
      inflight = self.inflight.get(key)
      if inflight is not None:
        sent, future = inflight
        if future.get_loop() is loop and sent >= since:
          return future, sent
    future = asyncio.ensure_future(self.request(key, fetch, started=now))
    future.add_done_callback(retrieve)
    self.inflight[key] = (now, future)
    return future, now

  def forget(self, key: Hashable):
    """Drop what is known of `key`, e.g. after a write that changes it: the next read asks again.

    A request already in flight still answers its own callers, but neither stores its
    answer nor serves later ones, since it may predate the write.
    """
    self.answers.pop(key, None)
    self.inflight.pop(key, None)

  async def request(
    self, key: Hashable, fetch: Callable[[], Awaitable[T]], *, started: float
  ) -> tuple[float, T]:
    """Run `fetch()` for `key`, storing its answer if it is still the key's latest request;
    returns when it arrived, in loop time, and the answer.

    A request stops being the latest when `forget` drops it or a fresh read (`ttl=None`)
    starts another.
    """
    try:
      value = await fetch()
      arrived = asyncio.get_running_loop().time()
      if self.latest_is_current(key):
        self.answers[key] = (started, value)
        self.arrived[key] = arrived
      return arrived, value
    finally:
      if self.latest_is_current(key):
        del self.inflight[key]

  def latest_is_current(self, key: Hashable) -> bool:
    """Whether the running task is the key's latest request."""
    inflight = self.inflight.get(key)
    return inflight is not None and inflight[1] is asyncio.current_task()


def failed(future: asyncio.Future[Any]) -> bool:
  """Whether a request ended without an answer."""
  return future.done() and (future.cancelled() or future.exception() is not None)


def retrieve(future: asyncio.Future[Any]):
  """Mark a shared request's failure as seen, so one nobody awaited any more isn't reported as never retrieved."""
  if not future.cancelled():
    future.exception()
