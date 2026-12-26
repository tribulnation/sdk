"""Folding Bitget's `books` channel pushes into whole books.

Every case below corrupts the book silently: nothing raises, the stream keeps
delivering, and the only symptom is prices that were never on the venue.
"""

from typing_extensions import Any, AsyncIterator, Literal, cast
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from tribulnation.bitget.market.impl import merged_books
from tribulnation.sdk.core import NetworkError
from typed_bitget.uta_streams.orderbook import OrderbookPush

T = datetime(2026, 9, 8, tzinfo=timezone.utc)


def push(
  action: Literal['snapshot', 'update'],
  bids: list[tuple[str, str]],
  asks: list[tuple[str, str]],
  seq: int = 1,
  pseq: int = 0,
) -> OrderbookPush:
  """One `books` push carrying a single levels entry."""
  frame: dict[str, Any] = {
    'action': action,
    'arg': {'instType': 'spot', 'topic': 'books', 'symbol': 'BTCUSDT'},
    'data': [
      {
        'b': [(Decimal(p), Decimal(q)) for p, q in bids],
        'a': [(Decimal(p), Decimal(q)) for p, q in asks],
        'ts': T,
        'seq': seq,
        'pseq': pseq,
      }
    ],
    'ts': T,
  }
  return cast(OrderbookPush, frame)


async def pushes(*frames: OrderbookPush) -> AsyncIterator[OrderbookPush]:
  """Replay a fixed sequence of pushes."""
  for frame in frames:
    yield frame


async def test_a_zero_size_removes_the_level():
  """Bitget withdraws a level by resending it with size zero (2 to 10 per live
  update), not by omitting it; a truthiness guard would keep it on the book."""
  books = [
    book
    async for book in merged_books(
      pushes(
        push('snapshot', [('100', '1'), ('99', '2')], [('101', '1')]),
        push('update', [('99', '0')], []),
      )
    )
  ]
  assert [e.price for e in books[1].bids] == [Decimal(100)]
  assert [e.price for e in books[1].asks] == [Decimal(101)]


async def test_an_update_replaces_a_level_and_adds_new_ones():
  """An update carries only the changed levels, each a full replacement."""
  books = [
    book
    async for book in merged_books(
      pushes(
        push('snapshot', [('100', '1')], [('101', '1')]),
        push('update', [('100', '3'), ('98', '5')], [('102', '7')]),
      )
    )
  ]
  assert [(e.price, e.qty) for e in books[1].bids] == [(100, 3), (98, 5)]
  assert [(e.price, e.qty) for e in books[1].asks] == [(101, 1), (102, 7)]


async def test_a_new_snapshot_replaces_the_book_instead_of_merging():
  """A `snapshot` replaces the book; merged, every level the venue dropped while the
  feed was away stays on the book forever."""
  books = [
    book
    async for book in merged_books(
      pushes(
        push('snapshot', [('100', '1'), ('99', '2')], []),
        push('snapshot', [('50', '4')], []),
      )
    )
  ]
  assert [e.price for e in books[1].bids] == [Decimal(50)]


async def test_a_delivered_book_is_never_mutated_by_a_later_push():
  """Each yielded book is frozen, so a subscriber's snapshot stays what it saw."""
  books = [
    book
    async for book in merged_books(
      pushes(
        push('snapshot', [('100', '1')], []),
        push('update', [('100', '0')], []),
      )
    )
  ]
  assert [e.price for e in books[0].bids] == [Decimal(100)]
  assert books[1].bids == []


async def test_the_first_update_may_follow_a_push_older_than_the_snapshot():
  """A stock token's snapshot is often numbered later than the last change it includes;
  taken for a lost update, the stream would fail on every connection."""
  books = [
    book
    async for book in merged_books(
      pushes(
        push('snapshot', [('100', '1')], [], seq=20),
        push('update', [('101', '2')], [], seq=30, pseq=15),
        push('update', [('100', '0')], [], seq=40, pseq=30),
      )
    )
  ]
  assert [e.price for e in books[-1].bids] == [Decimal(101)]


@pytest.mark.parametrize(
  'updates',
  [
    pytest.param([(40, 30)], id='first update after a newer push'),
    pytest.param([(30, 20), (50, 40)], id='later update after a newer push'),
    pytest.param([(30, 20), (50, 25)], id='later update after an older push'),
  ],
)
async def test_a_lost_update_fails_the_stream(updates: list[tuple[int, int]]):
  """A broken chain is a lost update: the stream fails rather than serve a wrong book,
  and a resubscribe starts from a fresh snapshot."""
  frames = [push('update', [], [], seq=seq, pseq=pseq) for seq, pseq in updates]
  with pytest.raises(NetworkError, match='BTCUSDT out of sequence'):
    async for _ in merged_books(pushes(push('snapshot', [], [], seq=20), *frames)):
      pass


async def test_an_update_without_a_snapshot_fails_the_stream():
  """It changes a book never received, so folding it would serve half a book."""
  with pytest.raises(NetworkError, match='out of sequence'):
    async for _ in merged_books(
      pushes(push('update', [('100', '1')], [], seq=30, pseq=20))
    ):
      pass
