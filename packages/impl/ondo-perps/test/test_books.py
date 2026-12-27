"""REST depth, and the shared stream of books."""

import asyncio
from decimal import Decimal

import pytest
from typing_extensions import Any

from tribulnation.ondo_perps import OndoPerpsMarket
from tribulnation.sdk import NetworkError
from tribulnation.sdk.market import Book

from .conftest import Fake

PERP = 'perp:XAU-USD.P'
SPOT = 'spot:SPY-USDC'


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


async def test_spot_depth_without_a_side(venue: OndoPerpsMarket, fake: Fake):
  """A side without orders is sent as null."""
  fake.replies['/v1/spot/depth']['result']['asks'] = None
  found = await venue.depth(SPOT)
  assert (len(found.bids), found.asks) == (2, [])


async def test_subscribers_share_one_subscription(venue: OndoPerpsMarket, fake: Fake):
  """Every subscriber gets each book; the last one to leave ends the subscription."""
  market = await venue.market(PERP)
  async with market.depth_stream() as whole, market.depth_stream(levels=1) as best:
    await fake.push('depthBooksPerps', book('3638.12'))
    first, second = await asyncio.gather(anext(aiter(whole)), anext(aiter(best)))
    assert (len(first.bids), len(second.bids)) == (2, 1)
    assert first.best_bid == second.best_bid
  assert [
    (f['op'], f['markets'], f['limit']) for f in fake.frames if f['op'] != 'login'
  ] == [
    ('subscribe', ['XAU-USD.P'], 100),
    ('unsubscribe', ['XAU-USD.P'], 100),
  ]


@pytest.mark.parametrize(
  'id,channel', [(PERP, 'depthBooksPerps'), (SPOT, 'depthBooksSpot')]
)
async def test_an_update_without_a_book_is_skipped(
  venue: OndoPerpsMarket, fake: Fake, id: str, channel: str
):
  """The first message can hold no book."""
  async with (await venue.market(id)).depth_stream() as books:
    asked = fake.frames[-1]
    assert (asked['channel'], asked['markets']) == (channel, [id.partition(':')[2]])
    await fake.push(channel)
    await fake.push(channel, book('3638.12', market=id.partition(':')[2]))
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
