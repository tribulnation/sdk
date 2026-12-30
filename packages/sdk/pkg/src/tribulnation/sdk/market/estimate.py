"""Estimated depth: one market's feeds combined, for `Market.estimated_depth_stream`."""

from typing_extensions import (
  TYPE_CHECKING,
  AsyncIterator,
  Sequence,
  TypedDict,
)
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from tribulnation.sdk.core import SkippingView, StreamInbox
from tribulnation.sdk.core.concurrency import managed_tasks
from .settings import Settings
from .types import Book, Depth
from .types.book import reading_books_only

if TYPE_CHECKING:
  from .market import Market


LEVELS = 100
"""Levels per side read from a feed that doesn't set its own. Full books can have
thousands, and every estimate walks them all."""


MOVED_AFTER = timedelta(seconds=1)
"""How far behind the best price a deeper feed's prices still stand. Beyond it they are taken
to have moved along with the best price."""


class Feed(TypedDict, total=False):
  """The `depth_stream` arguments that select one feed of a market."""

  levels: int
  """1 for the venue's best bid and ask feed; `LEVELS` when unset."""
  settings: Settings


@dataclass(kw_only=True, frozen=True)
class Snapshot:
  """A feed's latest book. Its levels are built once and shared by every estimate."""

  bids: tuple[Depth.Level, ...]
  asks: tuple[Depth.Level, ...]
  time: datetime | None
  """The book's exchange time, if the feed sends one."""
  received: datetime

  @classmethod
  def of(cls, book: Book, *, received: datetime) -> 'Snapshot':
    """`book`, received at `received` by the local clock."""
    as_of = book.time or received
    return cls(
      bids=tuple(Depth.Level(e.price, e.qty, as_of, e.price) for e in book.bids),
      asks=tuple(Depth.Level(e.price, e.qty, as_of, e.price) for e in book.asks),
      time=book.time,
      received=received,
    )

  def precedes(self, other: 'Snapshot') -> bool:
    """Whether this one is older, by exchange time; False unless both have one."""
    return self.time is not None and other.time is not None and self.time < other.time


def deepen(
  levels: tuple[Depth.Level, ...],
  deeper: tuple[Depth.Level, ...],
  *,
  sign: int,
  move: bool,
) -> tuple[Depth.Level, ...]:
  """Continue one side of the book with an older feed's levels beyond the last one held.

  Args:
    levels: The side so far, best first. An empty side stays empty.
    deeper: The same side of the older feed.
    sign: 1 for asks, -1 for bids.
    move: First move the older levels by the difference between the two best prices, as
      is always done when the best price has already passed most of them.
  """
  if levels and deeper:
    best, last = levels[0].price, levels[-1].price
    passed = sum((best - e.price) * sign > 0 for e in deeper)
    shift = best - deeper[0].price
    if shift and (move or passed > len(deeper) / 2):
      deeper = tuple(
        Depth.Level(e.price + shift, e.qty, e.as_of, e.observed_price) for e in deeper
      )
    return levels + tuple(
      e for e in deeper if e.price > 0 and (e.price - last) * sign > 0
    )
  else:
    return levels


def estimate(snapshots: Sequence[Snapshot]) -> Depth:
  """Combine the latest snapshot of each feed.

  The newest gives the best levels of both sides, so they never cross each other. An
  older one only counts if it is deeper than every newer one, for what lies beyond them,
  moved to the newest best price if it is more than `MOVED_AFTER` older or that price has
  passed most of its levels.

  Args:
    snapshots: At least one, shallowest feed first.
  """
  times = [s.time for s in snapshots if s.time is not None]
  if len(times) < len(snapshots):  # Exchange and local times don't compare.
    times = [s.received for s in snapshots]
  newest_first = sorted(range(len(snapshots)), key=lambda i: times[i], reverse=True)
  newest, *older = newest_first
  depth = newest
  bids, asks = snapshots[depth].bids, snapshots[depth].asks
  for i in older:
    if i > depth:
      depth = i
      move = times[newest] - times[i] > MOVED_AFTER
      bids = deepen(bids, snapshots[i].bids, sign=-1, move=move)
      asks = deepen(asks, snapshots[i].asks, sign=1, move=move)
  return Depth(bids=bids, asks=asks)


@asynccontextmanager
async def estimated_depth_stream(market: 'Market', feeds: Sequence[Feed]):
  """Estimate `market`'s depth from its `depth_stream` under each of `feeds`.

  The feeds open together, and the first to push gives the first estimate. Each estimate
  is built when it is read, from what every feed last pushed. A feed that cannot open,
  ends or fails ends the stream for its reader; a new stream starts empty.

  Args:
    feeds: The market's feeds, shallowest first.
  """
  latest: dict[int, Snapshot] = {}
  changed = StreamInbox[None].new(1, 'latest')

  async def read(i: int, feed: Feed):
    """Open feed `i` and keep its latest book, ignoring one older than what it sent."""
    reading_books_only.set(True)
    try:
      async with market.depth_stream(
        levels=feed.get('levels', LEVELS), settings=feed.get('settings', {})
      ) as books:
        async for book in books:
          snapshot = Snapshot.of(book, received=datetime.now(timezone.utc))
          if i not in latest or not snapshot.precedes(latest[i]):
            latest[i] = snapshot
            changed.push(None)
      changed.close()
    except Exception as e:
      changed.fail(e)

  async def estimates() -> AsyncIterator[Depth]:
    """One estimate per read, however many pushes came since the last."""
    async for _ in changed:
      yield estimate([latest[i] for i in sorted(latest)])

  async with managed_tasks(read(i, feed) for i, feed in enumerate(feeds)):
    yield SkippingView(estimates(), changed)
