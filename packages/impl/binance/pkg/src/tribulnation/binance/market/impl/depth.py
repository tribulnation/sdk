"""Binance order book streams, shared by every reader of one feed."""

from contextlib import asynccontextmanager

from typing_extensions import Any, AsyncIterable, AsyncIterator, Protocol

from tribulnation.sdk.core import OverflowPolicy, Subscription
from tribulnation.sdk.market import Book, detached_books
from typed_core.util import StreamManager

from .mixin import Shared, wrap_exceptions


class BookFeed(Protocol):
  """Opens one native feed, parsed into books. Every push is a full snapshot."""

  def __call__(self, *, keep_latest: bool) -> StreamManager[Book, Any, Any]: ...


@wrap_exceptions
async def translated(books: AsyncIterable[Book]) -> AsyncIterator[Book]:
  """Translate failures raised while iterating, not only during setup."""
  async for book in books:
    yield book


@asynccontextmanager
async def shared_books(
  shared: Shared,
  key: tuple[str, str, int],
  feed: BookFeed,
  *,
  levels: int | None,
  queue_size: int,
  overflow: OverflowPolicy,
) -> AsyncIterator[AsyncIterable[Book]]:
  """Read a feed through the one subscription its readers share.

  Binance's client refuses a second subscription to a feed on one connection. While every
  reader keeps only the newest book, so does the client: it never decodes a stale frame.

  Args:
    shared: The owner of the client and its subscriptions.
    key: The exchange, the symbol and the levels of the feed; 1 is `bookTicker`.
    feed: Opens the feed.
    levels: Keep at most this many levels per side of this reader's books.
    queue_size: Books buffered for this reader.
    overflow: What to do when the buffer is full.
  """

  @wrap_exceptions
  async def connect(*, keep_latest: bool) -> Subscription.Context[Book]:
    """Open the feed."""
    stream = await feed(keep_latest=keep_latest)
    return Subscription.Context(
      translated(stream), wrap_exceptions(stream.unsubscribe), lambda: stream.skipped
    )

  if key not in shared.depth:
    shared.depth[key] = Subscription(
      lambda: connect(keep_latest=False), lambda: connect(keep_latest=True)
    )
  async with shared.depth[key].subscribe(
    queue_size=queue_size, overflow=overflow
  ) as books:
    yield detached_books(books, levels)
