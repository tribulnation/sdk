"""Market data, on a real client of a local server that answers like Variational."""

from collections import defaultdict
from collections.abc import Iterator, Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import pairwise
from threading import Thread
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo
import json

import pytest
from typing_extensions import Any
from tribulnation.sdk.core import ApiError, AuthError, MissingData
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

    do_DELETE = do_GET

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
  """Rules, index and stats, in the shapes of the docs."""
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
  """What needs a key says so; the fees, always zero, do not."""
  async with venue.market() as sdk:
    fees = await sdk.perp.fees('BTC-PERP')
    assert (fees.maker_buy, fees.taker_sell) == (0, 0)
    with pytest.raises(AuthError):
      await sdk.perp.index('BTC-PERP')


@pytest.mark.parametrize(
  ('price', 'tick'),
  [('123456.7', '0.01'), ('123.4', '0.001'), ('1', '0.00001'), ('0.00123', '0.000001')],
)
def test_tick_size(price: str, tick: str):
  """The steps of the examples in Variational's docs."""
  assert tick_size(PRECISION, price=Decimal(price)) == Decimal(tick)


POSITION: Any = {
  'symbol': 'BTC-PERP',
  'size': '-2',
  'entry_price': '110',
  'mark_price': '100',
  'liquidation_price': '150',
  'leverage': '10',
  'margin_mode': 'cross',
  'initial_margin': '20',
  'maintenance_margin': '10',
  'unrealized_pnl': '20',
  'realized_pnl': '0',
  'cum_funding': '0',
}
MARGINS = {'initial_margin': '20', 'maintenance_margin': '10'}


def account(venue: Venue, *, isolated: Any = (), **position: Any):
  """Set the account: one position in BTC-PERP, another market's isolated one, and what is
  set aside per market."""
  row: Any = {**POSITION, **position}
  other: Any = {**POSITION, 'symbol': 'XAU-SWAP', 'margin_mode': 'isolated'}
  venue.answers['/v1/positions/BTC-PERP'] = row
  venue.answers['/v1/positions'] = {'results': [row, other]}
  venue.answers['/v1/account'] = {
    'equity': '500',
    'unrealized_pnl': '0',
    **MARGINS,
    'cross': {'balance': '400', 'available': '300', **MARGINS},
    'isolated': isolated,
  }


@pytest.mark.asyncio
async def test_position_and_cross_margin(venue: Venue):
  """The pool leaves isolated markets out, and backs the whole exchange."""
  account(venue)
  async with venue.market(private_key='33' * 32) as sdk:
    position = await sdk.perp.perp_position('BTC-PERP')
    assert (position.size, position.entry_price) == (-2, 110)
    assert position.liquidation_price == 150
    pool = await sdk.perp.perp_collateral('BTC-PERP')
    assert (pool.equity, pool.free_collateral, pool.margin_mode) == (400, 300, 'cross')
    assert pool.leverage == Decimal('0.5')
    assert await sdk.perp.perp_collateral() == pool
    assert await sdk.perp.leverage('BTC-PERP') == 10
    assert await sdk.perp.available_notional('BTC-PERP') == 3000
    venue.answers['/v1/positions'] = {'results': []}
    assert (await sdk.perp.perp_position('BTC-PERP')).size == 0


@pytest.mark.asyncio
async def test_isolated_margin(venue: Venue):
  """The market's own bucket; before it has one, the pool it would draw on."""
  bucket = {
    'symbol': 'BTC-PERP',
    'allocated': '40',
    'balance': '50',
    'available': '310',
  }
  account(venue, margin_mode='isolated', isolated=[{**bucket, **MARGINS}])
  async with venue.market(private_key='33' * 32) as sdk:
    margin = await sdk.perp.perp_collateral('BTC-PERP')
    assert (margin.equity, margin.free_collateral, margin.leverage) == (50, 310, 4)
    assert margin.margin_mode == 'isolated'
    assert await sdk.perp.available_notional('BTC-PERP') == 3100
    account(venue, margin_mode='isolated', size='0')
    margin = await sdk.perp.perp_collateral('BTC-PERP')
    assert (margin.equity, margin.free_collateral) == (0, 300)
    assert await sdk.perp.available_notional('BTC-PERP') == 3000


@pytest.mark.asyncio
async def test_no_leverage_or_unknown_mode(venue: Venue):
  """They raise instead of guessing."""
  account(venue, leverage=None, margin_mode='portfolio')
  async with venue.market(private_key='33' * 32) as sdk:
    with pytest.raises(MissingData):
      await sdk.perp.leverage('BTC-PERP')
    with pytest.raises(ApiError):
      await sdk.perp.perp_collateral('BTC-PERP')


@pytest.mark.asyncio
async def test_trades_history(venue: Venue):
  """Every page, signed by side, liquidations included."""
  start = datetime(2026, 1, 1, tzinfo=timezone.utc)
  path = '/v1/fills?symbol=BTC-PERP&start=1767225600000&end=1767229200000&limit=500'
  fill: Any = {
    'trade_id': 'a',
    'order_id': 'uuid',
    'client_order_id': 'bot:1',
    'symbol': 'BTC-PERP',
    'type': 'trade',
    'side': 'sell',
    'price': '100',
    'size': '2',
    'created_at': 1767226000000,
  }
  forced: Any = {**fill, 'trade_id': 'b', 'type': 'liquidation', 'side': 'buy'}
  forced |= {'order_id': None, 'client_order_id': None}
  venue.answers[path] = {'results': [fill], 'next': 'older'}
  venue.answers[f'{path}&cursor=older'] = {'results': [forced]}
  async with venue.market(private_key='33' * 32) as sdk:
    market = await sdk.perp.market('BTC-PERP')
    trades = await market.trades_history(start, start + timedelta(hours=1))
  assert [(t.id, t.order_id, t.qty) for t in trades] == [
    ('a', 'uuid', -2),
    ('b', None, 2),
  ]
  assert (trades[0].client_order_id, trades[0].maker, trades[0].fee) == (
    'bot:1',
    False,
    None,
  )


@pytest.mark.asyncio
async def test_trades_history_by_week(venue: Venue):
  """The venue refuses more than 7 days of one market, so each week is asked for, newest
  first, without overlap."""
  end = datetime(2026, 1, 16, tzinfo=timezone.utc)
  edges = [
    (end - timedelta(days=7), end),
    (end - timedelta(days=14, milliseconds=1), end - timedelta(days=7, milliseconds=1)),
    (end - timedelta(days=15), end - timedelta(days=14, milliseconds=2)),
  ]
  for n, (lower, upper) in enumerate(edges):
    window = f'start={lower.timestamp() * 1000:.0f}&end={upper.timestamp() * 1000:.0f}'
    venue.answers[f'/v1/fills?symbol=BTC-PERP&{window}&limit=500'] = {
      'results': [
        {
          'trade_id': str(n),
          'order_id': None,
          'client_order_id': None,
          'symbol': 'BTC-PERP',
          'type': 'trade',
          'side': 'buy',
          'price': '100',
          'size': '2',
          'created_at': int(upper.timestamp() * 1000),
        }
      ]
    }
  async with venue.market(private_key='33' * 32) as sdk:
    market = await sdk.perp.market('BTC-PERP')
    trades = await market.trades_history(end - timedelta(days=15), end)
  assert [t.id for t in trades] == ['0', '1', '2']


@pytest.mark.asyncio
async def test_trades_history_across_a_clock_change(venue: Venue):
  """The weeks are seven times 24 hours in any time zone, and leave no gap."""
  venue.answers = defaultdict(lambda: {'results': []}, venue.answers)
  madrid = ZoneInfo('Europe/Madrid')
  start, end = (
    datetime(2025, 10, 1, tzinfo=madrid),
    datetime(2025, 11, 1, 3, tzinfo=madrid),
  )
  async with venue.market(private_key='33' * 32) as sdk:
    market = await sdk.perp.market('BTC-PERP')
    await market.trades_history(start, end)
  asked = [
    parse_qs(urlsplit(p).query) for p in venue.asked if p.startswith('/v1/fills')
  ]
  weeks = [(int(q['start'][0]), int(q['end'][0])) for q in asked]
  assert weeks[0][1] == end.timestamp() * 1000
  assert weeks[-1][0] == start.timestamp() * 1000
  assert all(upper - lower <= 7 * 24 * 3_600_000 for lower, upper in weeks)
  assert all(later[0] - earlier[1] == 1 for later, earlier in pairwise(weeks))


@pytest.mark.asyncio
async def test_trades_history_stops_at_now(venue: Venue):
  """No request is spent on weeks to come."""
  venue.answers = defaultdict(lambda: {'results': []}, venue.answers)
  now = datetime.now(timezone.utc)
  async with venue.market(private_key='33' * 32) as sdk:
    market = await sdk.perp.market('BTC-PERP')
    await market.trades_history(now - timedelta(hours=1), now + timedelta(days=3650))
  assert len([path for path in venue.asked if path.startswith('/v1/fills')]) == 1


@pytest.mark.asyncio
async def test_open_orders_and_cancel_all(venue: Venue):
  """Stops are left out of the list, but the market's batch cancel takes them too."""
  row: Any = {
    'order_id': 'a',
    'client_order_id': None,
    'parent_order_id': None,
    'symbol': 'BTC-PERP',
    'side': 'sell',
    'type': 'limit',
    'status': 'open',
    'price': '110',
    'trigger_by': 'quote',
    'size': '2',
    'max_slippage': None,
    'reduce_only': False,
    'created_at': 1767226000000,
  }
  stop: Any = {**row, 'order_id': 'b', 'type': 'stop_loss', 'status': 'untriggered'}
  venue.answers['/v1/orders?symbol=BTC-PERP'] = {'results': [row, stop]}
  venue.answers['/v1/orders/batch?symbol=BTC-PERP'] = {'canceled': [row, stop]}
  async with venue.market(private_key='33' * 32) as sdk:
    market = await sdk.perp.market('BTC-PERP')
    orders = await market.open_orders()
    assert [(o.id, o.qty, o.active) for o in orders] == [('a', -2, True)]
    assert len((await market.cancel_open_orders())['canceled']) == 2
