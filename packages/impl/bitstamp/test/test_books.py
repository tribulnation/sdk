"""REST depth, and the shared stream of book snapshots."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from typed_bitstamp import NetworkError as ClientNetworkError
from typed_bitstamp.streams.public.order_book import OrderBookMessage

from tribulnation.bitstamp import BitstampMarket
from tribulnation.sdk import NetworkError
from tribulnation.sdk.market import Book

from .conftest import Fake

PERP = 'perp:BTC/USD-PERP'


async def test_depth_is_the_whole_book(venue: BitstampMarket, fake: Fake):
  """Without `levels` every level is served, timed to the microsecond."""
  book = await venue.depth(PERP)
  assert (len(book.bids), len(book.asks)) == (120, 109)
  assert book.best_bid == Book.Entry(Decimal('46832'), Decimal('0.78154'))
  assert book.best_ask.price > book.best_bid.price
  assert book.time == datetime(2026, 12, 23, 16, 49, 56, 931062, tzinfo=timezone.utc)
  assert fake.market.requests[-1] == (
    'order_book',
    {'market_symbol': 'btcusd-perp', 'group': 1},
  )


async def test_a_side_without_orders_is_empty(venue: BitstampMarket, fake: Fake):
  """Bitstamp leaves out the side: a disabled market has neither."""
  del fake.market.book['asks']
  book = await venue.depth(PERP)
  assert (len(book.bids), book.asks) == (120, [])


@pytest.mark.parametrize(
  'levels,bids,asks', [(1, 1, 1), (110, 110, 109), (10**6, 120, 109)]
)
async def test_depth_serves_at_most_levels(
  venue: BitstampMarket, levels: int, bids: int, asks: int
):
  """`levels` keeps the best ones; above the size of the book it changes nothing."""
  whole = await venue.depth(PERP)
  book = await venue.depth(PERP, levels=levels)
  assert (len(book.bids), len(book.asks)) == (bids, asks)
  assert (book.bids, book.asks) == (whole.bids[:levels], whole.asks[:levels])


async def test_a_failed_depth_raises_the_sdk_error(venue: BitstampMarket, fake: Fake):
  """Client errors become the SDK's."""
  market = await venue.market(PERP)
  fake.market.errors = [ClientNetworkError('dropped')]
  with pytest.raises(NetworkError):
    await market.depth()


@pytest.mark.parametrize('levels', [0, -1])
async def test_levels_below_one_are_refused(
  venue: BitstampMarket, fake: Fake, levels: int
):
  """Neither the read nor the stream reaches Bitstamp."""
  market = await venue.market(PERP)
  with pytest.raises(ValueError, match='levels'):
    await market.depth(levels=levels)
  with pytest.raises(ValueError, match='levels'):
    async with market.depth_stream(levels=levels):
      pass
  assert fake.market.requests == [('markets', {})]
  assert fake.streams.public.subscribed == []


@pytest.mark.parametrize('levels,served', [(None, 100), (3, 3), (500, 100)])
async def test_stream_serves_at_most_100_levels(
  venue: BitstampMarket,
  fake: Fake,
  book_message: OrderBookMessage,
  levels: int | None,
  served: int,
):
  """The channel pushes 100 levels per side, whatever is asked above that."""
  fake.streams.public.messages.put_nowait(book_message)
  async with venue.depth_stream(PERP, levels=levels) as stream:
    book = await anext(aiter(stream))
  assert (len(book.bids), len(book.asks)) == (served, served)
  assert book.best_bid == Book.Entry(Decimal('46789'), Decimal('0.34712'))
  assert book.time == book_message['data']['microtimestamp']


async def test_every_message_replaces_the_book(
  venue: BitstampMarket, fake: Fake, book_message: OrderBookMessage
):
  """Levels missing from the next snapshot are gone."""
  data = book_message['data']
  second: OrderBookMessage = {
    **book_message,
    'data': {**data, 'bids': data['bids'][5:]},
  }
  fake.streams.public.messages.put_nowait(book_message)
  fake.streams.public.messages.put_nowait(second)
  async with venue.depth_stream(PERP, queue_size=2, overflow='fail') as stream:
    books = aiter(stream)
    before, after = await anext(books), await anext(books)
  assert after.bids == before.bids[5:]


async def test_subscribers_share_one_subscription(
  venue: BitstampMarket, fake: Fake, book_message: OrderBookMessage
):
  """Two subscribers get their own copy, each with its own `levels`, and the channel is
  left with the last of them."""
  public = fake.streams.public
  async with venue.depth_stream(PERP, levels=2) as first:
    async with venue.depth_stream(PERP) as second:
      public.messages.put_nowait(book_message)
      small, large = await anext(aiter(first)), await anext(aiter(second))
      small.bids[0].qty = Decimal(0)
      assert (len(small.bids), len(large.bids)) == (2, 100)
      assert large.bids[0].qty == Decimal('0.34712')
    assert public.unsubscribed == []
  assert public.subscribed == public.unsubscribed == ['btcusd-perp']


async def test_a_dropped_connection_ends_every_stream(
  venue: BitstampMarket, fake: Fake, book_message: OrderBookMessage
):
  """Every subscriber gets the SDK's error, and subscribing again works."""
  public = fake.streams.public
  async with venue.depth_stream(PERP) as first, venue.depth_stream(PERP) as second:
    public.messages.put_nowait(ClientNetworkError('dropped'))
    for stream in (first, second):
      with pytest.raises(NetworkError, match='dropped'):
        await anext(aiter(stream))
  public.messages.put_nowait(book_message)
  async with venue.depth_stream(PERP) as stream:
    assert len((await anext(aiter(stream))).bids) == 100
  assert public.subscribed == ['btcusd-perp'] * 2


async def test_a_refused_subscription_raises_the_sdk_error(
  venue: BitstampMarket, fake: Fake, book_message: OrderBookMessage
):
  """A subscription that never opens gives the SDK's error, and trying again works."""
  public = fake.streams.public
  public.connect_errors = [ClientNetworkError('refused')]
  with pytest.raises(NetworkError, match='refused'):
    async with venue.depth_stream(PERP):
      pass
  public.messages.put_nowait(book_message)
  async with venue.depth_stream(PERP) as stream:
    assert len((await anext(aiter(stream))).bids) == 100
