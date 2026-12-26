"""Market data, on a real client of a local server that answers like Variational."""

from collections.abc import Iterator, Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import json

import pytest
from typing_extensions import Any
from tribulnation.sdk.core import AuthError, MissingData
from tribulnation.sdk.market import Book
from tribulnation.variational import VariationalMarket
from tribulnation.variational.market.markets import tick_size

SIZES = {'size_1k': 1_000, 'size_100k': 100_000, 'size_1m': 1_000_000}
RATE = {'annualized_rate': '0.1095', 'interval_rate': '0.0001'}
PRECISION: Any = {
  'min_decimal_figures': 2,
  'max_significant_figures': 6,
  'max_decimal_only_figures': 4,
}


def quotes(
  sizes: Mapping[str, tuple[str, str]], *, age: timedelta = timedelta(seconds=60)
) -> Any:
  """Quotes as Variational sends them, each a bid and an ask."""
  return {
    'updated_at': (datetime.now(timezone.utc) - age).isoformat(),
    'base': {'bid': '99.9', 'ask': '100.1'},
    **{size: {'bid': bid, 'ask': ask} for size, (bid, ask) in sizes.items()},
  }


def listing(ticker: str = 'BTC-PERP', **changes: Any) -> Any:
  """One market in the public statistics."""
  return {
    'ticker': ticker,
    'contract_type': 'perpetual',
    'mark_price': '100',
    'volume_24h': '5000.5',
    'open_interest': {'long_open_interest': '1', 'short_open_interest': '2'},
    'funding': {
      'last': RATE,
      'next': {**RATE, 'interval_rate': '-0.0002'},
      'interval_seconds': 28800,
      'next_timestamp': 1767323045,
    },
    'quotes': quotes({'size_1k': ('99', '101'), 'size_100k': ('98', '102')}),
    **changes,
  }


SWAP = {
  key: value
  for key, value in listing('XAU-SWAP', contract_type='swap', funding=None).items()
  if key != 'quotes'
}
"""A swap whose market is closed: it has no quotes."""


class Venue:
  """What the server answers, by path, and the paths asked for."""

  def __init__(self):
    """List one perpetual and one closed swap."""
    self.url = ''
    self.asked: list[str] = []
    self.answers: dict[str, Any] = {}
    self.list(listing(), SWAP)

  def list(self, *listings: Any):
    """Set the public statistics."""
    self.answers['/metadata/v2/stats'] = {
      'total_volume_24h': '1',
      'cumulative_volume': '1',
      'tvl': '1',
      'open_interest': '1',
      'num_markets': len(listings),
      'loss_refund': {'pool_size': '0', 'refunded_24h': '0'},
      'listings': listings,
    }

  def market(self, *, private_key: str | None = None) -> VariationalMarket:
    """The SDK venue, on a client of this server."""
    venue = VariationalMarket.new(private_key, public=private_key is None)
    client = venue.shared.client
    client.api.base_url = client.legacy_client.base_url = self.url
    return venue


@pytest.fixture
def venue() -> Iterator[Venue]:
  """A running venue."""
  venue = Venue()

  class Handler(BaseHTTPRequestHandler):
    """Answers what the test set."""

    def do_GET(self):
      """Answer one request."""
      venue.asked.append(self.path)
      body = json.dumps(venue.answers[self.path]).encode()
      self.send_response(200)
      self.send_header('Content-Length', str(len(body)))
      self.end_headers()
      self.wfile.write(body)

    def log_message(self, format: str, *args: object):
      """Stay quiet."""

  server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
  Thread(
    target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True
  ).start()
  venue.url = f'http://127.0.0.1:{server.server_port}'
  yield venue
  server.shutdown()
  server.server_close()


async def book_with(venue: Venue, **sizes: tuple[str, str]) -> Book:
  """The book of a market with these quotes."""
  venue.list(listing(quotes=quotes(sizes)))
  async with venue.market() as sdk:
    return await sdk.perp.depth('BTC-PERP')


@pytest.mark.asyncio
async def test_depth_gives_the_quotes_back(venue: Venue):
  """Trading a quoted size through the book costs what Variational quoted for it."""
  sizes = {
    'size_1k': ('99', '101'),
    'size_100k': ('98', '102'),
    'size_1m': ('90', '110'),
  }
  book = await book_with(venue, **sizes)
  assert len(book.bids) == len(book.asks) == 3
  for size, (bid, ask) in sizes.items():
    bought = book.market_buy_price(notional=Decimal(SIZES[size]))
    sold = book.market_sell_price(notional=Decimal(SIZES[size]))
    assert bought is not None and abs(bought - Decimal(ask)) < Decimal('1e-9')
    assert sold is not None and abs(sold - Decimal(bid)) < Decimal('1e-9')


@pytest.mark.asyncio
async def test_depth_with_a_better_price_for_more(venue: Venue):
  """The bigger size takes the worse price of the smaller one."""
  book = await book_with(venue, size_1k=('99', '101'), size_100k=('99.5', '100.5'))
  assert [level.price for level in book.asks] == [101]
  assert [level.price for level in book.bids] == [99]
  assert abs(book.best_ask.notional - 100_000) < Decimal('1e-9')


@pytest.mark.asyncio
async def test_depth_with_one_price_for_two_sizes(venue: Venue):
  """They are one level, up to the bigger size."""
  book = await book_with(
    venue,
    size_1k=('0.0312', '0.0313'),
    size_100k=('0.0312', '0.0313'),
    size_1m=('0.0311', '0.0314'),
  )
  assert [len(book.bids), len(book.asks)] == [2, 2]
  assert book.best_ask.price == Decimal('0.0313')
  assert abs(book.best_ask.notional - 100_000) < Decimal('1e-9')


@pytest.mark.asyncio
async def test_depth_stops_at_an_unusable_price(venue: Venue):
  """A size quoted at zero, or absurdly badly, ends its side, and only its side."""
  book = await book_with(
    venue, size_1k=('99', '100'), size_100k=('0', '101'), size_1m=('0', '2000')
  )
  assert [level.price for level in book.bids] == [99]
  assert len(book.asks) == 2
  assert book.market_buy_price(notional=Decimal(1_000_000)) is None


@pytest.mark.asyncio
async def test_depth_time_and_levels(venue: Venue):
  """The book has the quotes' own time, and `levels` keeps the best ones."""
  row = listing()
  venue.list(row)
  async with venue.market() as sdk:
    book = await sdk.perp.depth('BTC-PERP', levels=1)
  assert book.time == datetime.fromisoformat(row['quotes']['updated_at'])
  assert [level.price for level in book.asks] == [101]


@pytest.mark.asyncio
async def test_depth_without_usable_quotes(venue: Venue):
  """No quotes, or old ones, raise; tickers leave the prices out."""
  old = quotes({'size_1k': ('99', '101')}, age=timedelta(minutes=4))
  venue.list(listing(quotes=old), SWAP)
  async with venue.market() as sdk:
    with pytest.raises(MissingData, match='too long ago'):
      await sdk.perp.depth('BTC-PERP')
    with pytest.raises(MissingData, match='may be closed'):
      await sdk.perp.depth('XAU-SWAP')
    for ticker in (await sdk.perp.tickers()).values():
      assert (ticker.bid, ticker.ask) == (None, None)
      assert ticker.quote_volume_24h == Decimal('5000.5')


@pytest.mark.parametrize('sizes', [{}, {'size_1k': ('0', '0')}])
@pytest.mark.asyncio
async def test_depth_without_a_usable_size(venue: Venue, sizes: Any):
  """It raises instead of giving an empty book."""
  with pytest.raises(MissingData):
    await book_with(venue, **sizes)


@pytest.mark.asyncio
async def test_quote_age_limit(venue: Venue):
  """Quotes are used until they are 3 minutes old."""
  sizes = {'size_1k': ('99', '101')}
  recent, old = timedelta(minutes=2, seconds=55), timedelta(minutes=3, seconds=1)
  venue.list(
    listing(quotes=quotes(sizes, age=recent)),
    listing('ETH-PERP', quotes=quotes(sizes, age=old)),
  )
  async with venue.market() as sdk:
    assert (await sdk.perp.depth('BTC-PERP')).asks
    with pytest.raises(MissingData):
      await sdk.perp.depth('ETH-PERP')


@pytest.mark.asyncio
async def test_ttl(venue: Venue):
  """Without a `ttl` every read asks again; with one it may not."""
  async with venue.market() as sdk:
    await sdk.perp.tickers()
    await sdk.perp.tickers()
    assert len(venue.asked) == 2
    await sdk.perp.tickers(ttl=timedelta(minutes=1))
  assert len(venue.asked) == 2


@pytest.mark.asyncio
async def test_tickers_match_the_book(venue: Venue):
  """Bid, ask and sizes are the first level of `depth`."""
  async with venue.market() as sdk:
    book = await sdk.perp.depth('BTC-PERP')
    ticker = (await sdk.perp.tickers(['BTC-PERP']))['BTC-PERP']
  assert (ticker.bid, ticker.bid_qty) == (book.best_bid.price, book.best_bid.qty)
  assert (ticker.ask, ticker.ask_qty) == (book.best_ask.price, book.best_ask.qty)


@pytest.mark.asyncio
async def test_markets_share_one_read(venue: Venue):
  """Books read together cost one request: the reply has every market."""
  venue.list(listing(), listing('ETH-PERP'))
  async with venue.market() as sdk:
    assert await sdk.perp.markets() == ['BTC-PERP', 'ETH-PERP']
    for symbol in ('BTC-PERP', 'ETH-PERP'):
      await sdk.perp.depth(symbol)
  assert len(venue.asked) == 1


@pytest.mark.asyncio
async def test_funding(venue: Venue):
  """A perpetual's next payment; a swap has two rates, so none."""
  async with venue.market() as sdk:
    funding = await sdk.perp.next_funding('BTC-PERP')
    assert funding.rate == Decimal('-0.0002')
    assert funding.time == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert funding.interval == timedelta(hours=8)
    with pytest.raises(NotImplementedError):
      await sdk.perp.next_funding('XAU-SWAP')
    venue.list(listing(funding=None))
    with pytest.raises(MissingData):
      await sdk.perp.next_funding('BTC-PERP')


@pytest.mark.asyncio
async def test_unknown_market(venue: Venue):
  """It raises, one by one and in bulk."""
  async with venue.market() as sdk:
    with pytest.raises(ValueError):
      await sdk.perp.market('NOPE-PERP')
    with pytest.raises(ValueError):
      await sdk.perp.tickers(['NOPE-PERP'])


@pytest.mark.asyncio
async def test_with_an_api_key(venue: Venue):
  """Rules, index and stats, in the shapes of the docs: none has run on Variational yet."""
  price = {'symbol': 'BTC-PERP', 'mark_price': '123.4', 'index_price': '123.5'}
  swap = {'symbol': 'XAU-SWAP', 'mark_price': '4000', 'index_price': '4001'}
  venue.answers['/v1/tickers'] = {'results': [price, swap]}
  venue.answers['/v1/tickers/BTC-PERP'] = price
  venue.answers['/v1/instruments/BTC-PERP'] = {
    'symbol': 'BTC-PERP',
    'underlying': 'BTC',
    'settlement_asset': 'USDC',
    'status': 'open',
    'close_only': False,
    'margin_modes': ['cross'],
    'min_notional': '10',
    'size_step': '0.001',
    'price_precision': PRECISION,
    'contract_multiplier': 1,
  }
  async with venue.market(private_key='33' * 32) as sdk:
    rules = await sdk.perp.rules('BTC-PERP')
    assert (rules.tick_size, rules.step_size) == (Decimal('0.001'), Decimal('0.001'))
    assert (rules.min_value, rules.fee_asset, rules.api) == (10, 'USDC', True)
    assert await sdk.perp.index('BTC-PERP') == Decimal('123.5')
    stats = await sdk.perp.perp_stats()
    assert (stats['XAU-SWAP'].index, stats['XAU-SWAP'].funding) == (4001, None)
    assert stats['BTC-PERP'].index == Decimal('123.5')
    assert stats['BTC-PERP'].funding == Decimal('-0.0002')
    venue.answers['/v1/tickers'] = {'results': [price]}
    assert list(await sdk.perp.perp_stats()) == ['BTC-PERP']
    with pytest.raises(MissingData):
      await sdk.perp.perp_stats(['XAU-SWAP'])
    venue.answers['/v1/instruments/BTC-PERP']['close_only'] = True
    assert not (await sdk.perp.rules('BTC-PERP')).api


@pytest.mark.asyncio
async def test_without_an_api_key(venue: Venue):
  """What needs a key says so."""
  async with venue.market() as sdk:
    with pytest.raises(AuthError):
      await sdk.perp.index('BTC-PERP')


@pytest.mark.parametrize(
  ('price', 'tick'),
  [('123456.7', '0.01'), ('123.4', '0.001'), ('1', '0.00001'), ('0.00123', '0.000001')],
)
def test_tick_size(price: str, tick: str):
  """The steps of the examples in Variational's docs."""
  assert tick_size(PRECISION, price=Decimal(price)) == Decimal(tick)
