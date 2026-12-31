"""REST depth, and the shared stream of books."""

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any, Callable

from tribulnation.ondo_perps import OndoPerpsMarket
from tribulnation.sdk import NetworkError
from tribulnation.sdk.core import skipped
from tribulnation.sdk.market import Book

from .conftest import Fake

PERP = 'perp:XAU-USD.P'


@pytest.fixture(autouse=True)
def listed(fake: Fake):
  """List the perpetual whose book was recorded."""
  rows = fake.replies['/v1/markets']['result']['perps']['tradingPairs']
  rows.append({**rows[0], 'market': 'XAU-USD.P'})


def book(bid: str, *, market: str = 'XAU-USD.P') -> dict[str, Any]:
  """A book message with two levels per side."""
  return {
    'market': market,
    'time': '2026-12-26T22:13:31.063372297Z',
    'asks': [['3638.13', '3.547'], ['3638.16', '10.497']],
    'bids': [[bid, '29.143'], ['3600', '0.02']],
    'limit': 100,
  }


async def test_depth(venue: OndoPerpsMarket, fake: Fake):
  """The whole book the venue serves, best levels first."""
  found = await venue.depth(PERP)
  assert found.bids == [
    Book.Entry(Decimal('3638.12'), Decimal('29.143')),
    Book.Entry(Decimal('3638.09'), Decimal('0.02')),
  ]
  assert found.best_ask.price == Decimal('3638.13')
  assert found.time is not None
  assert fake.asked('/v1/perps/depth') == [{'market': 'XAU-USD.P', 'depth': '100'}]
  assert len((await venue.depth(PERP, levels=1)).bids) == 1


async def test_depth_without_a_side(venue: OndoPerpsMarket, fake: Fake):
  """A side without orders is empty."""
  fake.replies['/v1/perps/depth']['result']['asks'] = []
  found = await venue.depth(PERP)
  assert (len(found.bids), found.asks) == (2, [])


async def test_subscribers_share_one_subscription(venue: OndoPerpsMarket, fake: Fake):
  """Every subscriber gets each book; the last one to leave ends the subscription."""
  market = await venue.market(PERP)
  async with market.depth_stream() as whole, market.depth_stream(levels=0) as none:
    await fake.push('depthBooksPerps', book('3638.12'))
    first, second = await asyncio.gather(anext(aiter(whole)), anext(aiter(none)))
    assert (len(first.bids), len(second.bids)) == (2, 0)
  assert [
    (f['op'], f['markets'], f['limit']) for f in fake.frames if f['op'] != 'login'
  ] == [
    ('subscribe', ['XAU-USD.P'], 100),
    ('unsubscribe', ['XAU-USD.P'], 100),
  ]


def quote(bid: str, **changes: Any) -> dict[str, Any]:
  """A top-of-book message, last changed a second before `book`."""
  row: dict[str, Any] = {
    'market': 'XAU-USD.P',
    'time': '2026-12-26T22:13:30.063372297Z',
    'asks': [['3638.13', '3.547']],
    'bids': [[bid, '29.143']],
  }
  return row | changes


async def test_one_level_reads_the_top_of_book(venue: OndoPerpsMarket, fake: Fake):
  """`levels=1` subscribers share the top-of-book channel, beside the book channel every
  other `levels` reads."""
  market = await venue.market(PERP)
  async with (
    market.depth_stream(levels=1) as top,
    market.depth_stream(levels=1) as top_again,
    market.depth_stream(levels=2) as two,
    market.depth_stream() as whole,
  ):
    await fake.push('topOfBooksPerps', quote('3638.12'))
    await fake.push('depthBooksPerps', book('3638.11'))
    streams = (top, top_again, two, whole)
    found = await asyncio.gather(*(anext(aiter(s)) for s in streams))
  asked = [(f['channel'], f['markets']) for f in fake.frames if f['op'] == 'subscribe']
  assert asked == [
    ('topOfBooksPerps', ['XAU-USD.P']),
    ('depthBooksPerps', ['XAU-USD.P']),
  ]
  assert found[0] == found[1]
  assert found[0].bids == [Book.Entry(Decimal('3638.12'), Decimal('29.143'))]
  assert found[0].asks == [Book.Entry(Decimal('3638.13'), Decimal('3.547'))]
  assert [b.best_bid.price for b in found[2:]] == [Decimal('3638.11')] * 2
  assert found[0].time is not None and found[3].time is not None
  assert found[3].time - found[0].time == timedelta(seconds=1)


async def test_one_level_empty_side(venue: OndoPerpsMarket, fake: Fake):
  """A side without orders is empty."""
  async with (await venue.market(PERP)).depth_stream(levels=1) as books:
    await fake.push('topOfBooksPerps', quote('3638.12', asks=[]))
    found = await anext(aiter(books))
  assert (len(found.bids), found.asks) == (1, [])


async def test_each_market_has_its_own_stream(venue: OndoPerpsMarket, fake: Fake):
  """Two markets on one connection never mix."""
  gold, btc = await venue.market(PERP), await venue.market('perp:BTC-USD.P')
  async with gold.depth_stream() as first, btc.depth_stream() as second:
    await fake.push('depthBooksPerps', book('3638.12'))
    await fake.push('depthBooksPerps', book('3638.13', market='BTC-USD.P'))
    found = await asyncio.gather(anext(aiter(first)), anext(aiter(second)))
  assert [b.best_bid.price for b in found] == [Decimal('3638.12'), Decimal('3638.13')]


@pytest.mark.parametrize(
  ('levels', 'channel', 'message'),
  [(None, 'depthBooksPerps', book), (1, 'topOfBooksPerps', quote)],
)
async def test_a_slow_subscriber(
  venue: OndoPerpsMarket,
  fake: Fake,
  levels: int | None,
  channel: str,
  message: Callable[[str], dict[str, Any]],
):
  """It gets the newest book by default, and every book from a queue that holds them."""
  market = await venue.market(PERP)
  async with (
    market.depth_stream(levels=levels) as newest,
    market.depth_stream(levels=levels, queue_size=10, overflow='fail') as every,
    market.depth_stream(levels=levels, queue_size=10, overflow='fail') as watched,
  ):
    watching = aiter(watched)
    for bid in ('3636', '3637', '3638'):
      await fake.push(channel, message(bid))
      await anext(watching)
    books = aiter(every)
    assert [(await anext(books)).bids[0].price for _ in range(3)] == [3636, 3637, 3638]
    assert (await anext(aiter(newest))).bids[0].price == 3638
    assert skipped(newest) == 2


async def test_an_update_without_a_book_is_skipped(venue: OndoPerpsMarket, fake: Fake):
  """The first message can hold no book."""
  async with (await venue.market(PERP)).depth_stream() as books:
    asked = fake.frames[-1]
    assert (asked['channel'], asked['markets']) == ('depthBooksPerps', ['XAU-USD.P'])
    await fake.push('depthBooksPerps')
    await fake.push('depthBooksPerps', book('3638.12'))
    assert (await anext(aiter(books))).best_bid.price == Decimal('3638.12')


async def test_a_lost_connection_ends_the_stream(venue: OndoPerpsMarket, fake: Fake):
  """It raises, and the stream can be opened again."""
  market = await venue.market(PERP)
  with pytest.raises(NetworkError):
    async with market.depth_stream() as books:
      await fake.sockets[-1].close()
      await anext(aiter(books))
  async with market.depth_stream() as books:
    await fake.push('depthBooksPerps', book('3638.12'))
    assert (await anext(aiter(books))).best_bid.price == Decimal('3638.12')
