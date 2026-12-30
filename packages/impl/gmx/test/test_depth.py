"""The indicative book and its stream, through the public API against a local GMX."""

import asyncio
from collections.abc import AsyncIterable
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from tribulnation.gmx import GMXMarket
from tribulnation.gmx.market.markets import GMXPerpMarket
from tribulnation.sdk.core import NetworkError, NotSupported
from tribulnation.sdk.market import Book

from .conftest import ETH, PEPE, Venue


async def test_the_book_prices_an_opening_order_by_size(eth: GMXPerpMarket):
  """GMX's levels as they are, best first, with the time of their oldest price."""
  book = await eth.depth()
  assert (len(book.asks), len(book.bids)) == (16, 16)
  assert book.best_ask == Book.Entry(
    Decimal('1590.5717'), Decimal('0.00062870478475704')
  )
  assert book.best_bid.price == Decimal('1590.5436')
  small, large = (book.market_buy_price(notional=Decimal(usd)) for usd in (1, 10**6))
  assert small is not None and large is not None and small < large
  assert book.time == datetime.fromtimestamp(1798370920, timezone.utc)


async def test_levels_limits_the_book(eth: GMXPerpMarket):
  """On each side."""
  whole, top = await eth.depth(), await eth.depth(levels=2)
  assert (top.asks, top.bids) == (whole.asks[:2], whole.bids[:2])


async def test_a_market_without_room_has_an_empty_book(
  venue: Venue, eth: GMXPerpMarket
):
  """Which is an answer, not an error."""
  venue.answers['book'].update(asks=[], bids=[])
  book = await eth.depth()
  assert (book.asks, book.bids) == ([], [])


async def test_the_testnet_has_no_book(venue: Venue):
  """Said before asking for one."""
  async with venue.market('gmx_testnet') as gmx:
    market = await gmx.perp.market((await gmx.perp.markets())[0])
    with pytest.raises(NotSupported, match='testnet'):
      await market.depth()
    with pytest.raises(NotSupported, match='testnet'):
      async with market.depth_stream():
        pass


async def best_ask(books: AsyncIterable[Book]) -> Decimal:
  """The best ask of the next book."""
  async with asyncio.timeout(5):
    return (await anext(aiter(books))).best_ask.price


async def test_subscribers_share_one_book(venue: Venue, eth: GMXPerpMarket):
  """GMX's client takes one subscription to a channel. Each reader gets its own levels."""
  async with eth.depth_stream() as whole, eth.depth_stream(levels=1) as top:
    await venue.push(best_ask='1590.55')
    first = await anext(aiter(whole))
    second = await anext(aiter(top))
  assert (len(first.asks), len(second.asks)) == (16, 1)
  assert first.best_ask.price == second.best_ask.price == Decimal('1590.55')
  assert first.best_ask is not second.best_ask
  assert len(venue.subscriptions) == 1


async def test_a_book_can_be_opened_again(venue: Venue, eth: GMXPerpMarket):
  """After its last reader left."""
  for price in ('1590.55', '1590.56'):
    async with eth.depth_stream() as books:
      await venue.push(best_ask=price)
      assert await best_ask(books) == Decimal(price)
  assert len(venue.subscriptions) == 2


async def test_the_stream_rides_a_closed_connection(
  venue: Venue, gmx: GMXMarket, eth: GMXPerpMarket
):
  """GMX closes them all every 12 to 18 minutes. Every book goes on over one new one."""
  pepe = await gmx.perp.market(PEPE)
  async with eth.depth_stream(), pepe.depth_stream():
    await venue.restart()
    await venue.subscribed(4)
  before, after = venue.subscriptions[:2], venue.subscriptions[2:]
  assert {channel for _, channel in after} == {channel for _, channel in before}
  assert venue.connects == 2


async def test_the_reader_only_sees_a_gap(venue: Venue, eth: GMXPerpMarket):
  """The reopened book starts whole."""
  async with eth.depth_stream() as books:
    await venue.push(best_ask='1590.55')
    assert await best_ask(books) == Decimal('1590.55')
    await venue.restart()
    await venue.subscribed(2)
    await venue.push(best_ask='1590.56')
    assert await best_ask(books) == Decimal('1590.56')


async def test_a_stream_that_stays_down_ends(venue: Venue, eth: GMXPerpMarket):
  """After several attempts, with the SDK's error."""
  async with eth.depth_stream() as books:
    venue.down = True
    await venue.restart()
    with pytest.raises(NetworkError):
      await best_ask(books)
  assert venue.connects > 2


async def test_leaving_the_client_ends_its_books(venue: Venue):
  """A reader that outlives the client does not open another connection."""
  gmx = venue.market()
  async with gmx:
    eth = await gmx.perp.market(ETH)
    stream = eth.depth_stream()
    books = await stream.__aenter__()
  with pytest.raises(NetworkError, match='closed'):
    await best_ask(books)
  await stream.__aexit__(None, None, None)
  assert venue.connects == 1


async def test_indicative_prices_are_not_estimated(eth: GMXPerpMarket):
  """Nobody's orders rest at the book's prices."""
  with pytest.raises(NotImplementedError, match='indicative'):
    async with eth.estimated_depth_stream():
      pass
