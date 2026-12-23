"""Discovery, snapshots, rules and what is not served, through the public API against the fake venue."""

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from tribulnation.gtrade.market.markets import GTradePerpMarket
from tribulnation.sdk.core import ApiError, MissingData
from tribulnation.sdk.market import Fees, Order

from .conftest import Venue
from .rows import MARKET, Row, collaterals, fill, market, pair_interest, price


ETH = 'arbitrum-usdc:ETH/USD'
COLLATERALS = '/trading-variables/collaterals'
DELISTED = 'arbitrum-usdc:MATIC/USD'


async def test_markets_are_the_listed_ones_quoted_in_usd(venue: Venue):
  """Delisted markets and other quotes are left out, from one cached read."""
  async with venue.public() as gtrade:
    assert [row['id'] for row in await gtrade.exchanges()] == ['arbitrum-usdc']
    assert await gtrade.perp.markets() == [MARKET, ETH]
    assert await gtrade.perp.markets() == [MARKET, ETH]
  assert len(venue.requests('GET', '/markets')) == 1


async def test_a_delisted_market_still_opens(venue: Venue):
  """A position left on it has to be closed."""
  async with venue.public() as gtrade:
    exchange = await gtrade.exchange('arbitrum-usdc')
    delisted = await exchange.market(DELISTED)
    assert delisted.id == f'gtrade:arbitrum-usdc:{DELISTED}'


@pytest.mark.parametrize(
  'id',
  ['BTC/USD', 'base-usdc:BTC/USD', 'arbitrum-usdc:USD/JPY', 'arbitrum-usdc:NO/USD'],
)
async def test_other_market_ids_are_refused(venue: Venue, id: str):
  """Without the exchange, of another one, quoted in another currency, or unknown."""
  async with venue.public() as gtrade:
    with pytest.raises(ValueError, match='gTrade'):
      await gtrade.perp.market(id)


async def test_tickers_are_the_newest_usdc_fill(venue: Venue):
  """Leverage updates, profit withdrawals and other collaterals are not USDC fills, and
  a market without a fill keeps its ticker."""
  venue.answer(
    'GET',
    '/api/trading-history/24h',
    [
      fill(action='TradeLeverageUpdate', price=1),
      fill(action='TradePosPnlRealized', price=2),
      fill(collateralIndex=1, price=3),
      fill(action='TradeClosedLIQ', price=70001.5),
      fill(price=70000),
    ],
  )
  async with venue.public() as gtrade:
    tickers = await gtrade.perp.tickers()
    assert {id: ticker.last for id, ticker in tickers.items()} == {
      MARKET: Decimal('70001.5'),
      ETH: None,
    }
    assert list(await gtrade.perp.tickers([DELISTED])) == [DELISTED]
    assert await gtrade.perp.tickers([]) == {}
  (first, _) = venue.requests('GET', '/api/trading-history/24h')
  assert first.query['chainId'] == '42161'


async def test_a_ticker_goes_by_time_not_by_place_in_the_list(venue: Venue):
  """The venue lists some fills a second out of order."""
  venue.answer(
    'GET',
    '/api/trading-history/24h',
    [
      fill(date='2026-11-09T17:48:36.000Z', price=70000),
      fill(date='2026-11-09T17:48:37.000Z', price=70001),
    ],
  )
  async with venue.public() as gtrade:
    assert (await gtrade.perp.tickers())[MARKET].last == Decimal('70001')


async def test_perp_stats_have_prices_and_open_interest_without_funding(venue: Venue):
  """Open interest is found by the pair's index, not by position in the list."""
  venue.answer('GET', '/markets', {'data': [market('ETH/USD', pairIndex=1), market()]})
  eth: Row = {
    'oiLongToken': '10000000000000000000',
    'oiShortToken': '7914200000000000000',
  }
  interests: list[Row] = [pair_interest(), {**pair_interest(), 'token': eth}]
  venue.answer('GET', COLLATERALS, collaterals(interests=interests))
  async with venue.public() as gtrade:
    stats = await gtrade.perp.perp_stats()
  assert stats[MARKET].index == Decimal('75817.8')
  assert stats[MARKET].mark == Decimal('74504')
  assert stats[MARKET].open_interest == Decimal('4.944692015579276795')
  assert stats[MARKET].funding is None
  assert stats[ETH].open_interest == Decimal('17.9142')


@pytest.mark.parametrize(
  'missing', [[price()], [price(), price('ETH/USD', index=None)]]
)
async def test_a_market_without_an_index_is_left_out_unless_named(
  venue: Venue, missing: list[Row]
):
  """The venue leaves some prices out for a while."""
  venue.answer('GET', '/prices', {'data': missing})
  venue.answer('GET', COLLATERALS, collaterals())
  async with venue.public() as gtrade:
    assert list(await gtrade.perp.perp_stats()) == [MARKET]
    with pytest.raises(MissingData) as error:
      await gtrade.perp.perp_stats([MARKET, ETH])
  assert (error.value.market_id, error.value.field) == (ETH, 'index')


async def test_a_venue_error_becomes_the_sdk_error(venue: Venue):
  """Every request translates the client's errors."""
  venue.refuse('GET', '/markets', 'NOT_READY', status=503)
  async with venue.public() as gtrade:
    with pytest.raises(ApiError):
      await gtrade.perp.markets()


async def test_rules_come_from_the_market_row(venue: Venue):
  """Precisions are decimals, and the open and close rates are one."""
  async with venue.public() as gtrade:
    rules = await (await gtrade.perp.market(ETH)).rules()
  assert rules.fee_asset == 'USDC'
  assert (rules.tick_size, rules.step_size) == (Decimal('0.01'), Decimal('0.0001'))
  assert rules.min_value == Decimal('0.550001375')
  rate = Decimal('0.00035')
  assert rules.fees == Fees.symmetric(maker=rate, taker=rate)
  assert rules.api


@pytest.mark.parametrize(
  'row', [market(maxLeverage='1'), market(isOpen=False)], ids=['delisted', 'closed']
)
async def test_rules_refetch_whether_the_market_trades(venue: Venue, row: Row):
  """A market is disabled, or its session closes, while the list is cached."""
  async with venue.public() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    venue.answer('GET', '/markets', {'data': [row]})
    assert (await btc.rules()).api
    assert not (await btc.rules(refetch=True)).api


async def test_rules_have_no_fees_when_closing_costs_another_rate(venue: Venue):
  """The SDK's rates tell buys from sells, not opens from closes."""
  fees: Row = {
    'openFeeRate': '0.00035',
    'closeFeeRate': '0.0005',
    'minPositionSizeUsd': '285.715',
  }
  venue.answer('GET', '/markets', {'data': [market(fees=fees)]})
  async with venue.public() as gtrade:
    assert (await (await gtrade.perp.market(MARKET)).rules()).fees is None


async def test_index_is_read_again_each_time(venue: Venue):
  """The index, not the mark, and never a cached one."""
  async with venue.public() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    venue.answer('GET', '/prices', {'data': [price()]})
    assert await btc.index() == Decimal('75817.8')
    venue.answer('GET', '/prices', {'data': [price(index='75818')]})
    assert await btc.index() == Decimal('75818')


@pytest.mark.parametrize('prices', [[], [price(index=None)]])
async def test_a_missing_index_raises(venue: Venue, prices: list[Row]):
  """The mark does not stand in for it."""
  venue.answer('GET', '/prices', {'data': prices})
  async with venue.public() as gtrade:
    with pytest.raises(MissingData) as error:
      await (await gtrade.perp.market(MARKET)).index()
  assert (error.value.market_id, error.value.field) == (MARKET, 'index')


START = datetime(2026, 11, 9, tzinfo=timezone.utc)
END = datetime(2026, 11, 10, tzinfo=timezone.utc)
ORDER: Order = {'type': 'MARKET', 'qty': Decimal('0.001'), 'price': Decimal(75000)}


async def stream_depth(market: GTradePerpMarket):
  """Open the depth stream."""
  async with market.depth_stream():
    pass


UNSERVED: dict[str, tuple[Callable[[GTradePerpMarket], Awaitable[object]], str]] = {
  'depth': (lambda m: m.depth(), 'no order book'),
  'depth_stream': (stream_depth, 'no order book'),
  'candles': (lambda m: m.candles('1h', START, END), 'mark prices'),
  'next_funding': (lambda m: m.next_funding(), 'continuously'),
  'funding_rates': (lambda m: m.funding_rates(START, END), 'continuously'),
  'funding_payments': (lambda m: m.funding_payments(START, END), 'continuously'),
  'perp_collateral': (lambda m: m.perp_collateral(), 'no shared collateral'),
  'collateral': (lambda m: m.collateral(), 'no shared collateral'),
  'replace_order': (lambda m: m.replace_order('1', ORDER), 'market orders'),
  'replace_orders': (lambda m: m.replace_orders([('1', ORDER)]), 'market orders'),
}
"""How to call each method gTrade cannot serve, and part of the reason it gives."""


@pytest.mark.parametrize('method', UNSERVED)
async def test_what_the_venue_cannot_serve_says_why(venue: Venue, method: str):
  """Without asking the venue anything."""
  call, reason = UNSERVED[method]
  async with venue.public() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    asked = len(venue.calls)
    with pytest.raises(NotImplementedError, match=reason):
      await call(btc)
    assert len(venue.calls) == asked
