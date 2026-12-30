"""Perpetuals: discovery, rules and public data."""

import asyncio
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

from typing_extensions import Any

import pytest
from typed_bingx.core.envelope import error
from typed_core import PaginatedResponse

from tribulnation.bingx.market.exchanges import BingXPerpExchange
from tribulnation.sdk.core import BadRequest, skipped
from tribulnation.sdk.market import NextFunding, PerpStats, Ticker

from .conftest import T0, Fake, contract_row

D = Decimal
HOUR = timedelta(hours=1)


def premium(symbol: str = 'BTC-USDT') -> dict[str, Any]:
  """Index, mark and funding of a contract."""
  return {
    'symbol': symbol,
    'indexPrice': D('47262.1'),
    'markPrice': D('47260.5'),
    'lastFundingRate': D('0.0001'),
    'nextFundingTime': T0 + HOUR,
    'fundingIntervalHours': 8,
  }


async def test_markets(fake: Fake):
  """Contracts whose market is closed are listed, delisted and coming ones are not. A
  coin's exchange has its own contracts, whose ids stay on `perp`."""
  fake.swap_market.contracts.return_value = [
    contract_row('BTC-USDT'),
    contract_row('TSLA-USDT', status=25),
    contract_row('OLD-USDT', status=0),
    contract_row('NEW-USDT', status=5),
    contract_row('BTC-USDC', 'USDC'),
  ]
  assert await fake.perps.markets() == ['BTC-USDT', 'TSLA-USDT', 'BTC-USDC']
  usdc = BingXPerpExchange(shared=fake.shared, coin='USDC')
  assert await usdc.markets() == ['BTC-USDC']
  assert (await usdc.market('BTC-USDC')).id == 'bingx:perp:BTC-USDC'
  with pytest.raises(ValueError, match='OLD-USDT'):
    await fake.perps.market('OLD-USDT')
  with pytest.raises(ValueError, match='BTC-USDT'):
    await usdc.market('BTC-USDT')
  fake.swap_market.contracts.assert_awaited_once()


async def test_demo_has_usdt_contracts_only(demo: Fake):
  """BingX lists one in USDC there, and says that they are not available. Fees are paid in
  virtual money."""
  assert await demo.perps.markets() == ['BTC-USDT']
  assert (await demo.perp.rules()).fee_asset == 'VST'


async def test_rules(fake: Fake):
  """The step comes from the precision, not from the minimum."""
  rules = await fake.perp.rules()
  assert (rules.tick_size, rules.step_size) == (D('0.1'), D('0.0001'))
  assert (rules.fixed_min_qty, rules.min_value) == (D('0.0001'), 2)
  assert rules.fees is not None and rules.fees.taker_buy == D('0.0005')
  assert (rules.fee_asset, rules.api) == ('USDT', True)
  assert (await fake.perp_usdc.rules()).fee_asset == 'USDC'


@pytest.mark.parametrize('row', [{'status': 25}, {'apiStateOpen': False}])
async def test_a_closed_market_takes_no_api_orders(fake: Fake, row: dict[str, Any]):
  """It is listed all the same."""
  fake.swap_market.contracts.return_value = [contract_row('BTC-USDT', **row)]
  assert not (await fake.perp.rules()).api
  fake.swap_market.contracts.return_value = [contract_row('BTC-USDT')]
  assert (await fake.perp.rules(refetch=True)).api


async def test_tickers(fake: Fake):
  """One request, only listed contracts, and none for a selection without any."""
  row: dict[str, Any] = {
    'symbol': 'BTC-USDT',
    'lastPrice': D(100),
    'bidPrice': D(99),
    'bidQty': D(1),
    'askPrice': D(101),
    'askQty': D(2),
    'volume': D(10),
    'quoteVolume': D(1000),
  }
  fake.swap_market.ticker.return_value = [row, {**row, 'symbol': 'OLD-USDT'}]
  tickers = await fake.perps.tickers()
  assert list(tickers) == ['BTC-USDT']
  assert tickers['BTC-USDT'].base_volume_24h == 10
  assert await fake.perps.tickers(['ETH-USDT']) == {}
  fake.swap_market.ticker.assert_awaited_once()


async def test_a_ticker_without_orders_or_trades(fake: Fake):
  """BingX sends 0 for what there is not."""
  zero = dict.fromkeys(
    ['lastPrice', 'bidPrice', 'bidQty', 'askPrice', 'askQty', 'volume', 'quoteVolume'],
    D('0.0'),
  )
  fake.swap_market.ticker.return_value = [{'symbol': 'BTC-USDT', **zero}]
  tickers = await fake.perps.tickers()
  assert tickers['BTC-USDT'] == Ticker(base_volume_24h=D(0), quote_volume_24h=D(0))


async def test_perp_stats(fake: Fake):
  """No open interest: BingX gives its value only."""
  fake.swap_market.premium_index.return_value = [premium(), premium('OLD-USDT')]
  assert await fake.perps.perp_stats() == {
    'BTC-USDT': PerpStats(
      index=D('47262.1'),
      mark=D('47260.5'),
      funding=D('0.0001'),
      next_funding_time=T0 + HOUR,
      funding_interval=8 * HOUR,
    )
  }
  assert await fake.perps.perp_stats(['ETH-USDT']) == {}
  fake.swap_market.premium_index.assert_awaited_once_with(None)


async def test_index_and_next_funding(fake: Fake):
  """BingX answers one contract without a list. A closed market has no index."""
  fake.swap_market.premium_index.return_value = premium()
  assert await fake.perp.index() == D('47262.1')
  assert await fake.perp.next_funding() == NextFunding(
    rate=D('0.0001'), time=T0 + HOUR, interval=8 * HOUR
  )
  fake.swap_market.premium_index.side_effect = error(109415, 'the market is closed')
  with pytest.raises(BadRequest):
    await fake.perp.index()


async def test_funding_rates(fake: Fake):
  """One page of the SDK for each of the client's, unchanged in order."""

  async def fetch(cursor: int) -> tuple[list[dict[str, Any]], int | None]:
    """Two pages of one rate, the newest first."""
    row: dict[str, Any] = {'fundingRate': D(cursor), 'fundingTime': T0 - cursor * HOUR}
    return [row], cursor + 1 if cursor == 1 else None

  fake.swap_market.funding_rate_paged.return_value = PaginatedResponse(1, fetch)
  pages = [page async for page in fake.perp.funding_rates(T0 - 9 * HOUR)]
  assert [[(rate.rate, rate.time) for rate in page] for page in pages] == [
    [(1, T0 - HOUR)],
    [(2, T0 - 2 * HOUR)],
  ]
  fake.swap_market.funding_rate_paged.assert_called_once_with(
    'BTC-USDT', start_time=T0 - 9 * HOUR, end_time=None, limit=1000
  )


@pytest.mark.parametrize('second', [[], [{'fundingRate': D(1), 'fundingTime': T0}]])
async def test_an_empty_page_of_funding_is_asked_for_twice(
  fake: Fake, second: list[dict[str, Any]]
):
  """BingX was once seen to answer nothing for a range with rates."""
  fetch = AsyncMock(side_effect=[([], None), (second, None)])
  fake.swap_market.funding_rate_paged.return_value = PaginatedResponse(1, fetch)
  assert len(await fake.perp.funding_rates(T0)) == len(second)
  assert fetch.await_count == 2


async def test_candles(fake: Fake):
  """Windows of 1000 opens, whose end BingX leaves out. They come out oldest first,
  without quote volume."""

  async def klines(symbol: str, **request: Any) -> list[dict[str, Any]]:
    """The last two candles of the window, newest first."""
    assert request['time_zone'] == 0 and request['limit'] == 1000
    prices = {'open': D(1), 'high': D(4), 'low': D(1), 'close': D(2), 'volume': D(10)}
    end = request['end_time']
    return [{**prices, 'time': end - HOUR}, {**prices, 'time': end - 2 * HOUR}]

  fake.swap_market.klines.side_effect = klines
  end = T0 + 1001 * HOUR
  pages = [page async for page in fake.perp.candles('1h', T0, end)]
  requests = [c.kwargs for c in fake.swap_market.klines.await_args_list]
  assert [(r['start_time'], r['end_time']) for r in requests] == [
    (T0, T0 + 1000 * HOUR),
    (T0 + 1000 * HOUR, end),
  ]
  assert [[candle.time for candle in page] for page in pages] == [
    [T0 + 998 * HOUR, T0 + 999 * HOUR],
    [T0 + 1000 * HOUR],  # The one before it is outside the window.
  ]
  assert (pages[0][0].high, pages[0][0].quote_volume) == (4, None)


BOOK: dict[str, Any] = {
  'bids': [(D(99 - i), D(1)) for i in range(7)],
  'asks': [(D(107 - i), D(1)) for i in range(7)],  # The best is last.
}


@pytest.mark.parametrize(
  ('levels', 'limit', 'kept'), [(None, 1000, 7), (3, 5, 3), (6, 10, 6), (5000, 1000, 7)]
)
async def test_depth(fake: Fake, levels: int | None, limit: int, kept: int):
  """BingX takes a few depths, so the smallest that covers the levels is trimmed."""
  fake.swap_market.depth.return_value = {'T': T0, **BOOK}
  book = await fake.perp.depth(levels=levels)
  fake.swap_market.depth.assert_awaited_once_with('BTC-USDT', limit=limit)
  assert (book.best_bid.price, book.best_ask.price, book.time) == (99, 101, T0)
  assert len(book.bids) == len(book.asks) == kept


@pytest.mark.parametrize(
  ('levels', 'level'), [(None, 100), (2, 5), (6, 10), (500, 100)]
)
async def test_the_book_stream(fake: Fake, levels: int | None, level: int):
  """BTC and ETH in USDT come every 200 ms, the rest every 500. The spot pair of the same
  symbol has a stream of its own."""
  async with (
    fake.perp.depth_stream(levels=levels) as books,
    fake.perp_usdc.depth_stream(levels=levels),
    fake.btc.depth_stream(levels=5),
  ):
    await fake.swap_books.queue.put({'ts': T0, 'data': BOOK})
    book = await anext(aiter(books))
  assert (book.best_ask.price, book.time) == (101, T0)
  assert fake.swap_books.requests == [
    (('BTC-USDT',), {'level': level, 'interval': '200ms'}),
    (('BTC-USDC',), {'level': level, 'interval': '500ms'}),
  ]
  assert len(fake.books.requests) == 1


def quote(second: int = 0, **changes: Decimal) -> dict[str, Any]:
  """A `bookTicker` message, sent a second after its change."""
  row: dict[str, Any] = {'b': D(99), 'B': D(1), 'a': D(101), 'A': D(2)}
  changed = T0 + timedelta(seconds=second)
  return {'data': row | changes | {'T': changed, 'E': changed + timedelta(seconds=1)}}


async def test_one_level_reads_the_best_bid_and_offer(fake: Fake):
  """It has a feed of its own, shared, beside the deeper one, and the matching time."""
  async with (
    fake.perp_usdc.depth_stream(levels=1) as one,
    fake.perp_usdc.depth_stream(levels=1) as again,
    fake.perp_usdc.depth_stream(levels=5) as deep,
  ):
    await fake.swap_quotes.queue.put(quote())
    await fake.swap_books.queue.put({'ts': T0, 'data': BOOK})
    book, same, whole = [await anext(aiter(s)) for s in (one, again, deep)]
  assert (book.best_bid.price, book.best_bid.qty) == (99, 1)
  assert (book.best_ask.price, book.best_ask.qty) == (101, 2)
  assert book.time == T0 and same == book
  assert len(whole.bids) == 5
  assert fake.swap_quotes.requests == [(('BTC-USDC',), {})]
  assert fake.swap_books.requests == [
    (('BTC-USDC',), {'level': 5, 'interval': '500ms'})
  ]
  assert fake.swap_quotes.closed == fake.swap_books.closed == 1


async def test_one_level_reads_the_depth_where_the_quotes_are_worse(
  fake: Fake, demo: Fake
):
  """BTC and ETH in USDT have a faster depth, and demo trading sends no quotes."""
  usdc: Any = (('BTC-USDC',), {'level': 5, 'interval': '500ms'})
  usdt: Any = (('BTC-USDT',), {'level': 5, 'interval': '200ms'})
  for client, market, request in (
    (fake, fake.perp, usdt),
    (demo, demo.perp_usdc, usdc),
  ):
    async with market.depth_stream(levels=1) as books:
      await client.swap_books.queue.put({'ts': T0, 'data': BOOK})
      book = await anext(aiter(books))
    assert (len(book.bids), len(book.asks), book.time) == (1, 1, T0)
    assert client.swap_books.requests == [request]
    assert client.swap_quotes.requests == []


async def test_an_empty_side_of_the_quote(fake: Fake):
  """A zero price or size is no level."""
  stream = fake.perp_usdc.depth_stream(levels=1, queue_size=10, overflow='fail')
  async with stream as books:
    await fake.swap_quotes.queue.put(quote(a=D(0), A=D(0)))
    await fake.swap_quotes.queue.put(quote(B=D(0)))
    it = aiter(books)
    no_asks, no_bids = await anext(it), await anext(it)
  assert (len(no_asks.bids), no_asks.asks) == (1, [])
  assert (no_bids.bids, len(no_bids.asks)) == ([], 1)


async def test_only_the_latest_quote_is_kept(fake: Fake):
  """The default delivery skips an unread quote for a newer one, and counts it."""
  async with fake.perp_usdc.depth_stream(levels=1) as books:
    await fake.swap_quotes.queue.put(quote())
    await fake.swap_quotes.queue.put(quote(1))
    await asyncio.sleep(0.01)
    book = await anext(aiter(books))
    assert skipped(books) == 1
  assert book.time == T0 + timedelta(seconds=1)


async def test_fees(fake: Fake):
  """The account's own rates."""
  fake.swap_account.commission_rate.return_value = {
    'commission': {
      'makerCommissionRate': D('0.0001'),
      'takerCommissionRate': D('0.0004'),
    }
  }
  fees = await fake.perp.fees()
  assert (fees.maker_buy, fees.taker_sell) == (D('0.0001'), D('0.0004'))


async def test_no_trades_stream(fake: Fake):
  """BingX does not say whether such a fill was as maker."""
  with pytest.raises(NotImplementedError, match='maker'):
    async with fake.perp.trades_stream():
      pass
