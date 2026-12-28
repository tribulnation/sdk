"""Time each order request spends in the gateway, summarised per venue and operation.

A request's time splits into four parts that add up to `total`:

1. `queue`: from reading the request to its task running, while the event loop is busy.
2. `out`: until the venue has been called: resolving, signing, encoding, writing.
3. `venue`: the longest single wait of the call, which is the venue's round trip.
4. `back`: until the reply is written: decoding, mapping, encoding.

The venue's part is recognised by watching the call from outside, so it works for every
venue and transport: a call runs in steps, and between two of them it waits.
"""

from collections import defaultdict
from collections.abc import Coroutine, Generator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing_extensions import Any, Generic, TypeVar
import asyncio
import logging
import math
import time

from . import codec

T = TypeVar('T')

log = logging.getLogger(__name__)
"""Setting this logger to INFO is what turns the timings on."""
INTERVAL = 60.0
"""Seconds between summaries."""

OrderReq = (
  codec.PlaceOrderReq
  | codec.CancelOrderReq
  | codec.ReplaceOrderReq
  | codec.ReplaceOrdersReq
  | codec.CancelOpenOrdersReq
)
"""The requests that are timed."""


@dataclass(slots=True, eq=False)
class Timing:
  """When one request reached each point, in `time.perf_counter` seconds."""

  received: float
  started: float = 0.0
  sent: float = 0.0
  """Start of the longest wait."""
  answered: float = 0.0
  """End of the longest wait."""
  replied: float = 0.0
  failed: bool = False
  market: str = ''
  """`<exchange>:<symbol>`, see `public_market`."""

  def __post_init__(self):
    self.started = self.sent = self.answered = time.perf_counter()

  @property
  def total(self) -> float:
    """Seconds from reading the request to writing its reply."""
    return self.replied - self.received

  @property
  def own(self) -> float:
    """`total` without the venue's part."""
    return self.total - (self.answered - self.sent)

  def parts(self) -> dict[str, float]:
    """Seconds per part, then `total`."""
    return {
      'queue': self.started - self.received,
      'out': self.sent - self.started,
      'venue': self.answered - self.sent,
      'back': self.replied - self.answered,
      'total': self.total,
    }


@dataclass(slots=True, eq=False)
class Watched(Generic[T]):
  """Awaits `call`, noting its longest wait in `timing`."""

  call: Coroutine[Any, Any, T]
  timing: Timing

  def __await__(self) -> Generator[Any, Any, T]:
    call, timing, clock = self.call, self.timing, time.perf_counter
    longest = 0.0
    error: BaseException | None = None
    try:
      while True:
        try:
          waited_on = call.send(None) if error is None else call.throw(error)
        except StopIteration as done:
          return done.value
        left = clock()
        try:
          yield waited_on
          error = None
        except BaseException as thrown:  # a cancellation, for the call to handle
          error = thrown
        back = clock()
        if back - left > longest:
          longest, timing.sent, timing.answered = back - left, left, back
    finally:
      waited_on = error = None  # they would keep the call's frames alive
      if not longest:  # it never waited, so there is no venue part
        timing.sent = timing.answered = clock()


def public_market(market_id: str) -> str:
  """`market_id` without what names the account: its key, and a subaccount suffix."""
  _, _, address = market_id.partition(':')
  exchange, _, symbol = address.partition(':')
  return f'{exchange.partition(".")[0]}:{symbol}'


def operation(msg: OrderReq) -> str:
  """What `msg` is summarised under: its tag, and for a placement how it executes."""
  if isinstance(msg, codec.PlaceOrderReq):
    confirmed = ' confirm' if isinstance(msg.confirm, float | int) else ''
    return f'place_order {msg.order["type"]}{confirmed}'
  else:
    return codec.tag(msg)


@dataclass(eq=False)
class OrderTimings:
  """The requests of the current window, by venue and operation."""

  window: defaultdict[tuple[str, str], list[Timing]] = field(
    default_factory=lambda: defaultdict(list)
  )

  def record(self, timing: Timing, msg: OrderReq, *, venue: str):
    """Add a request whose reply was just written."""
    timing.replied = time.perf_counter()
    timing.market = public_market(msg.market_id)
    self.window[venue, operation(msg)].append(timing)

  def report(self):
    """Log the window and start a new one."""
    window = dict(self.window)
    self.window.clear()
    wall = time.time() - time.perf_counter()
    for (venue, op), timings in sorted(window.items()):
      log.info('%s %s %s', venue, op, summary(timings))
      by_total = max(timings, key=lambda t: t.total)
      by_own = max(timings, key=lambda t: t.own)
      log.info('%s %s slowest: %s', venue, op, describe(by_total, wall))
      if by_own is not by_total:
        log.info('%s %s slowest here: %s', venue, op, describe(by_own, wall))

  @asynccontextmanager
  async def reporting(self):
    """Report every `INTERVAL` while the body runs, and once more at its end."""

    async def loop():
      while True:
        await asyncio.sleep(INTERVAL)
        self.report()

    task = asyncio.create_task(loop(), name='gateway-order-timings')
    try:
      yield
    finally:
      task.cancel()
      await asyncio.gather(task, return_exceptions=True)
      self.report()


def summary(timings: Sequence[Timing]) -> str:
  """`n=… failed=… | queue p50=… p90=… p99=… max=… | out …`, exact nearest-rank quantiles."""
  parts = [t.parts() for t in timings]
  out = [f'n={len(timings)} failed={sum(t.failed for t in timings)}']
  for name in parts[0]:
    values = sorted(p[name] for p in parts)
    quantiles = ' '.join(
      f'p{q}={ms(values[math.ceil(q / 100 * len(values)) - 1])}' for q in (50, 90, 99)
    )
    out.append(f'{name} {quantiles} max={ms(values[-1])}')
  return ' | '.join(out)


def describe(timing: Timing, wall: float) -> str:
  """One request: when it was received (UTC), its market and its parts.

  Args:
    timing: The request.
    wall: What to add to a `perf_counter` reading to get Unix time.
  """
  at = datetime.fromtimestamp(timing.received + wall, timezone.utc)
  parts = ' '.join(f'{name}={ms(value)}' for name, value in timing.parts().items())
  failed = ' failed' if timing.failed else ''
  return f'{at:%Y-%m-%dT%H:%M:%S.%f}Z {timing.market} {parts}{failed}'


def ms(seconds: float) -> str:
  """Milliseconds, to 10 µs."""
  return f'{seconds * 1e3:.2f}ms'
