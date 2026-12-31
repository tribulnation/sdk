"""The virtual order book, through the public API against the fake venue."""

from collections.abc import AsyncIterable
from decimal import Decimal

import pytest
from tribulnation.sdk.core import MissingData, NetworkError
from tribulnation.sdk.market import Book

from .conftest import ETH, PriceFeed, Venue
from .rows import MARKET, ZEC_BANDS, Row, market, price, variables, zec

VARIABLES = '/trading-variables'
MARK = Decimal(500)


async def book_at(venue: Venue, parameters: Row, *, spread: str = '0') -> Book:
  """The book of BTC/USD at a mark of 500, with these contract parameters."""
  venue.answer('GET', '/markets', {'data': [market(spreadRate=spread)]})
  venue.answer('GET', '/prices', {'data': [price(mark='500')]})
  venue.answer('GET', VARIABLES, parameters)
  async with venue.public() as gtrade:
    return await (await gtrade.perp.market(MARKET)).depth()


def impact(price: Decimal | None) -> float:
  """How far a fill price is from the mark, in the contract's unit: 1e-12 of it."""
  assert price is not None
  return float((price / MARK - 1) * 10**12)


@pytest.mark.parametrize(
  ('usd', 'bought', 'sold'),
  [
    (100, 103069 - 106115371, -18379216 - 106910923),
    (100_000, 112116992 + 291214738, -86300613 - 504319948),
    (1_000_000, 1592647672 + 3864886557, -943512578 - 4087994462),
  ],
)
async def test_fills_cost_what_the_contract_says(
  venue: Venue, usd: int, bought: int, sold: int
):
  """The volume and the skew impacts that the contract's own functions gave for ZEC/USD,
  with recent volume on one side only."""
  book = await book_at(venue, zec())
  buy = book.market_buy_price(notional=Decimal(usd))
  sell = book.market_sell_price(notional=Decimal(usd))
  assert impact(buy) == pytest.approx(bought, abs=5)
  assert impact(sell) == pytest.approx(sold, abs=5)


async def test_a_size_between_two_levels_is_close(venue: Venue):
  """The sell of ZEC/USD that was sent, and the impact it had on the chain."""
  book = await book_at(venue, zec())
  sell = book.market_sell_price(notional=Decimal('135226.230599'))
  # Its skew was measured at another price, where the same USD are fewer tokens.
  tokens = Decimal('135226.230599') / MARK
  skew = (Decimal('-26.777404302176976719') - tokens / 2) / 1257 / 2
  assert impact(sell) == pytest.approx(-112933502 + float(skew) * 1e10, rel=0.02)


async def test_the_spread_is_all_that_a_pair_without_depth_pays(venue: Venue):
  """Half of it on each side, at any size."""
  book = await book_at(venue, variables(), spread='0.0004')
  (ask,), (bid,) = book.asks, book.bids
  assert (ask.price, bid.price) == (Decimal('500.1'), Decimal('499.9'))
  assert (ask.notional, bid.notional) == pytest.approx((10_000_000, 10_000_000))
  assert book.time is not None


async def test_only_recent_volume_counts(venue: Venue):
  """The last four windows; and none at all when opening is exempt."""
  sold = ('0', '35577563061902400000000')
  fresh = await book_at(venue, zec(volumes={}))
  assert (await book_at(venue, zec(volumes={4: sold}))).bids == fresh.bids
  last = await book_at(venue, zec(volumes={3: sold}))
  assert last.best_bid.price < fresh.best_bid.price
  assert last.asks == fresh.asks


async def test_a_pair_exempt_from_volume_only_pays_the_spread(venue: Venue):
  """Its bands are there, and do not count."""
  exempt = variables(bands=ZEC_BANDS, exempt=True)
  assert (await book_at(venue, exempt)).best_ask.price == MARK


def packed(total: int, shares: list[int]) -> Row:
  """Depth bands on both sides, ending at `shares` ten-thousandths of `total` USD."""
  slot1 = total + sum(share << (32 + 16 * i) for i, share in enumerate(shares[:14]))
  slot2 = sum(share << (16 * i) for i, share in enumerate(shares[14:]))
  return {
    'aboveSlot1': str(slot1),
    'aboveSlot2': str(slot2),
    'belowSlot1': str(slot1),
    'belowSlot2': str(slot2),
  }


async def test_a_better_price_further_out_is_averaged_in(venue: Venue):
  """The offset rises to 0.9% within 3,100 USD, and by 0.1% in the next 996,200: past the
  first, more size gets a better price at the margin. Were those levels just sorted, the
  first ones would be too good."""
  shares = [10 + i for i in range(22)] + [9993 + i for i in range(8)]
  book = await book_at(venue, variables(bands=packed(1_000_000, shares)))
  assert len(book.asks) > 1
  filled = Decimal(0)
  for level in book.asks:
    filled += level.notional
    if 3100 < filled < 999_300:
      # The mean offset: over the 22 bands, 1,000 then 100 USD each, and the line after.
      offsets = [0, 130, 260, 390, 520, 650, 780, 910, 1000, 1330, 1670, 2000]
      offsets += [2330, 2670, 3000, 3600, 4200, 4800, 5400, 6000, 7000, 8000, 9000]
      area = 65_000 + sum(sum(pair) * 50 for pair in zip(offsets[1:], offsets[2:]))
      rest = float(filled) - 3100
      area += rest * (9000 + 1000 * rest / 996_200 / 2)
      impact_ppm = area / float(filled) / 2
      fill = book.market_buy_price(notional=filled * Decimal('0.999999999999'))
      assert impact(fill) == pytest.approx(impact_ppm * 1e6, rel=1e-6)
      break
  else:
    pytest.fail('No level ends on the flat part')


async def test_a_side_ends_with_its_bands(venue: Venue):
  """What traded has used them already, and all of them may be gone."""
  bands = packed(1000, [(i + 1) * 10_000 // 30 for i in range(30)])
  usd = 10**18
  bought = {0: (str(400 * usd), str(1000 * usd))}
  book = await book_at(venue, variables(bands=bands, volumes=bought))
  assert sum(level.notional for level in book.asks) == pytest.approx(600)
  assert book.bids == []


@pytest.mark.parametrize(
  'row', [market(maxLeverage='1'), market(isOpen=False)], ids=['delisted', 'closed']
)
async def test_a_market_that_takes_no_positions_has_an_empty_book(
  venue: Venue, row: Row
):
  """It has no price either."""
  venue.answer('GET', '/markets', {'data': [row]})
  venue.answer('GET', '/prices', {'data': []})
  venue.answer('GET', VARIABLES, variables())
  async with venue.public() as gtrade:
    assert await (await gtrade.perp.market(MARKET)).depth() == Book()


@pytest.mark.parametrize('state', [1, 2], ids=['close-only', 'paused'])
async def test_the_book_is_empty_while_the_venue_takes_no_positions(
  venue: Venue, state: int
):
  """On every market."""
  book = await book_at(venue, variables(state=state))
  assert (book.asks, book.bids) == ([], [])


async def test_an_open_market_without_a_price_has_no_book(venue: Venue):
  """The venue leaves some prices out for a while."""
  venue.answer('GET', '/prices', {'data': []})
  venue.answer('GET', VARIABLES, variables())
  async with venue.public() as gtrade:
    with pytest.raises(MissingData) as error:
      await (await gtrade.perp.market(MARKET)).depth()
  assert (error.value.market_id, error.value.field) == (MARKET, 'mark')


async def test_levels_limits_the_book(venue: Venue):
  """On each side."""
  venue.answer('GET', VARIABLES, zec())
  async with venue.public() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    whole, top = await btc.depth(), await btc.depth(levels=2)
  assert (top.asks, top.bids) == (whole.asks[:2], whole.bids[:2])
  assert len(whole.asks) > 50


async def best_ask(books: AsyncIterable[Book]) -> Decimal:
  """The best ask of the next book."""
  return (await anext(aiter(books))).best_ask.price


async def test_the_stream_follows_the_prices(venue: Venue, price_feed: PriceFeed):
  """Two markets share one subscription, and another market's price gives no book."""
  venue.answer('GET', '/markets', {'data': [market(), market('ETH/USD', pairIndex=1)]})
  venue.answer('GET', VARIABLES, variables())
  price_feed.snapshot = [price(mark='500'), price('ETH/USD', mark='20')]
  spread = Decimal('1.00005')
  async with venue.public() as gtrade:
    btc, eth = await gtrade.perp.market(MARKET), await gtrade.perp.market(ETH)
    async with (
      btc.depth_stream(queue_size=10, overflow='fail') as btc_books,
      eth.depth_stream(queue_size=10, overflow='fail') as eth_books,
    ):
      assert await best_ask(btc_books) == 500 * spread
      await price_feed.push(1, price('ETH/USD', mark='21'))
      await price_feed.push(2, price(mark='501'))
      assert await best_ask(btc_books) == 501 * spread
      assert await best_ask(eth_books) == 20 * spread
      assert await best_ask(eth_books) == 21 * spread
    assert len(price_feed.subscriptions) == 1
  assert len(venue.requests('GET', VARIABLES)) == 1


async def test_a_missed_price_ends_the_stream(venue: Venue, price_feed: PriceFeed):
  """Subscribing again starts from a new snapshot."""
  venue.answer('GET', VARIABLES, variables())
  async with venue.public() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    async with btc.depth_stream() as books:
      await best_ask(books)
      await price_feed.push(2, price(mark='501'))
      with pytest.raises(NetworkError, match='skipped'):
        await best_ask(books)
    price_feed.snapshot = [price(mark='502')]
    async with btc.depth_stream() as books:
      assert await best_ask(books) == 502 * Decimal('1.00005')


async def test_a_changed_book_does_not_come_back(venue: Venue, price_feed: PriceFeed):
  """The reader may consume the levels of a book; the next one is whole."""
  venue.answer('GET', VARIABLES, variables())
  price_feed.snapshot = [price(mark='500')]
  async with venue.public() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    async with btc.depth_stream() as books:
      first = await anext(aiter(books))
      first.buy(qty=first.best_ask.qty / 2)
      await price_feed.push(1, price('ETH/USD', mark='21'))
      await price_feed.push(2, price(mark='501'))
      second = await anext(aiter(books))
  assert second.best_ask.notional == pytest.approx(10_000_000)
  assert second.best_ask.price > first.best_ask.price


async def test_indicative_prices_are_not_estimated(venue: Venue):
  """Nobody's orders rest at the book's prices."""
  async with venue.public() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    with pytest.raises(NotImplementedError, match='indicative'):
      async with btc.estimated_depth_stream():
        pass
