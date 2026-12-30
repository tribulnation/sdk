"""Rules, depth and its diff stream, candles, tickers, perpetual stats and funding."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typing_extensions import Any, AsyncIterator
from typed_core.util import Stream

from tribulnation.nado.core import Shared
from tribulnation.nado.market.markets import NadoPerpMarket, NadoSpotMarket
from tribulnation.nado.market.stats import EMPTY_SIDE_X18, next_hour, side
from tribulnation.sdk import NetworkError
from tribulnation.sdk.core import skipped
from tribulnation.sdk.market import Book, RemainingPositionLimit

from .conftest import X18, symbol

T0 = datetime(2026, 11, 17, 10, 27, 40, tzinfo=timezone.utc)


def btc(shared: Shared) -> NadoPerpMarket:
  """BTC-PERP over `shared`."""
  return NadoPerpMarket(shared=shared, symbol='BTC-PERP', product_id=2)


def at(ms: int) -> datetime:
  """`T0` plus `ms` milliseconds."""
  return T0 + timedelta(milliseconds=ms)


def levels(*rows: tuple[int, str]) -> list[tuple[int, int]]:
  """Venue levels from `(price, size)`."""
  return [(price * X18, int(Decimal(size) * X18)) for price, size in rows]


async def test_rules_and_spot_assets(shared: Shared):
  """Ticks, steps and the minimum notional are x18; spot rules name USDT0 as quote."""
  r = await btc(shared).rules()
  assert (r.tick_size, r.step_size, r.min_value, r.fee_asset, r.api) == (
    Decimal(1),
    Decimal('0.00005'),
    Decimal(100),
    'USDT0',
    True,
  )
  assert r.fees is not None and r.fees.taker_buy == Decimal('0.00035')
  s = await NadoSpotMarket(shared=shared, symbol='KBTC', product_id=1).rules()
  assert (s.base, s.quote) == ('KBTC', 'USDT0')


async def test_untradable_markets_are_not_api_tradable(shared: Shared):
  """Only `live` markets take every order type."""
  shared.symbols['BTC-PERP']['trading_status'] = 'reduce_only'
  assert not (await btc(shared).rules()).api


async def test_depth_stream_applies_diffs_past_the_snapshot(shared: Shared, fake: Any):
  """Diffs already in the snapshot are skipped, later ones applied (0 deletes), and a
  diff that does not chain onto the last one ends the stream."""
  diffs: list[Any] = [
    {
      'min_timestamp': at(-20),
      'max_timestamp': at(-10),
      'last_max_timestamp': at(-30),
      'bids': levels((99, '5')),
      'asks': [],
    },
    {
      'min_timestamp': at(5),
      'max_timestamp': at(10),
      'last_max_timestamp': at(-10),
      'bids': levels((100, '0'), (98, '2')),
      'asks': levels((102, '3')),
    },
    {
      'min_timestamp': at(50),
      'max_timestamp': at(60),
      'last_max_timestamp': at(30),
      'bids': [],
      'asks': [],
    },
  ]

  async def pushed() -> AsyncIterator[Any]:
    for d in diffs:
      yield d

  async def unsubscribe():
    pass

  async def book_depth(product_id: int) -> Stream[Any, Any, Any]:
    assert product_id == 2
    return Stream(reply=None, stream=pushed(), unsubscribe=unsubscribe)

  async def market_liquidity(*, product_id: int, depth: int) -> Any:
    assert (product_id, depth) == (2, 100)
    return {
      'bids': levels((100, '1'), (99, '2')),
      'asks': levels((101, '1')),
      'timestamp': T0,
      'product_id': 2,
    }

  fake.streams.book_depth = book_depth
  fake.gateway.market_liquidity = market_liquidity
  seen: list[Book] = []
  with pytest.raises(NetworkError):
    async with btc(shared).depth_stream(queue_size=10, overflow='fail') as stream:
      async for book in stream:
        seen.append(book)
  assert [(e.price, e.qty) for e in seen[0].bids] == [(100, 1), (99, 2)]
  assert [(e.price, e.qty) for e in seen[1].bids] == [(99, 2), (98, 2)]
  assert [(e.price, e.qty) for e in seen[1].asks] == [(101, 1), (102, 3)]
  assert seen[1].time == at(10) and len(seen) == 2


async def test_candles_stop_before_start(shared: Shared, fake: Any):
  """Newest first from `max_time`; the exclusive end and the start are applied."""
  hour = timedelta(hours=1)

  def candle(t: datetime) -> Any:
    return {
      'product_id': 2,
      'granularity': 3600,
      'submission_idx': 1,
      'timestamp': t,
      'open_x18': X18,
      'high_x18': 2 * X18,
      'low_x18': X18,
      'close_x18': X18,
      'volume': 3 * X18,
    }

  class Pager:
    def via(self, call: Any) -> Any:
      async def pages() -> AsyncIterator[list[Any]]:
        yield [candle(T0), candle(T0 - hour)]
        yield [candle(T0 - 2 * hour), candle(T0 - 3 * hour)]
        raise AssertionError('walked past start')

      return pages()

  def candlesticks_paged(**kwargs: Any) -> Any:
    assert kwargs['granularity'] == 3600 and kwargs['max_time'] == T0
    return Pager()

  fake.archive.candlesticks_paged = candlesticks_paged
  rows = await btc(shared).candles('1h', T0 - 2 * hour, T0)
  assert [c.time for c in rows] == [T0 - hour, T0 - 2 * hour]
  assert rows[0].volume == 3 and rows[0].quote_volume is None


async def test_next_funding_is_per_hourly_settlement(shared: Shared, fake: Any):
  """The venue's 24-hour rate and premium over 24, settling on the next hour."""

  async def funding_rate(product_id: int) -> Any:
    return {
      'product_id': 2,
      'funding_rate_x18': 24 * 10**12,
      'update_time': T0,
      'premium_x18': -48 * 10**12,
    }

  fake.archive.funding_rate = funding_rate
  f = await btc(shared).next_funding()
  assert (f.rate, f.premium, f.interval) == (
    Decimal('0.000001'),
    Decimal('-0.000002'),
    timedelta(hours=1),
  )
  assert f.time == datetime(2026, 11, 17, 11, tzinfo=timezone.utc)
  assert next_hour(datetime(2026, 11, 17, 11, tzinfo=timezone.utc)).hour == 12


async def test_tickers_join_the_archive_and_the_gateway(shared: Shared, fake: Any):
  """Last price and volumes from the archive (floats, read back as sent), best levels
  from the gateway; an empty side is `None`."""

  async def tickers(market: str) -> Any:
    assert market == 'perp'
    return {
      'BTC-PERP_USDT0': {
        'product_id': 2,
        'last_price': 64304.1,
        'base_volume': 3277.38125,
        'quote_volume': 2.5,
      }
    }

  async def market_prices(ids: list[int]) -> Any:
    assert sorted(ids) == [2, 4]
    return {'market_prices': [{'product_id': 2, 'bid_x18': 64243 * X18, 'ask_x18': 0}]}

  fake.archive_v2.tickers = tickers
  fake.gateway.market_prices = market_prices
  from tribulnation.nado.market.exchanges import NadoPerpExchange

  out = await NadoPerpExchange(shared=shared).tickers()
  t = out['BTC-PERP']
  assert (t.last, t.bid, t.ask, t.base_volume_24h) == (
    Decimal('64304.1'),
    Decimal(64243),
    None,
    Decimal('3277.38125'),
  )
  assert out['ETH-PERP'].last is None


@pytest.mark.parametrize('price_x18', [0, EMPTY_SIDE_X18, 2**127, -(2**127)])
def test_empty_side_sentinels_are_none(price_x18: int):
  """The gateway's empty-side sentinels (`0`, the i128 bounds) are no best level."""
  assert side(price_x18) is None


def test_quoted_side_is_x18_price():
  """A real best level reads as its x18 price."""
  assert side(170 * X18) == Decimal(170)


def serve_book(fake: Any, diffs: list[Any]):
  """Answer `book_depth` with `diffs` and `market_liquidity` with a snapshot at `T0`."""

  async def pushed() -> AsyncIterator[Any]:
    for d in diffs:
      yield d

  async def unsubscribe():
    pass

  async def book_depth(product_id: int) -> Stream[Any, Any, Any]:
    return Stream(reply=None, stream=pushed(), unsubscribe=unsubscribe)

  async def market_liquidity(*, product_id: int, depth: int) -> Any:
    return {
      'bids': levels((100, '1')),
      'asks': levels((101, '1')),
      'timestamp': T0,
      'product_id': 2,
    }

  fake.streams.book_depth = book_depth
  fake.gateway.market_liquidity = market_liquidity


def diff(last: int, first: int, max: int, *bids: tuple[int, str]) -> Any:
  """A `book_depth` diff after the one ending `last` ms past `T0`."""
  return {
    'min_timestamp': at(first),
    'max_timestamp': at(max),
    'last_max_timestamp': at(last),
    'bids': levels(*bids),
    'asks': [],
  }


async def test_a_diff_lost_right_after_the_snapshot_ends_the_stream(
  shared: Shared, fake: Any
):
  """The first diff past the snapshot must chain onto one the snapshot holds: when the
  diff bridging it is lost (the next one follows a diff ending past the snapshot), the
  book would miss that diff's levels, so the stream ends with `NetworkError`."""
  serve_book(fake, [diff(10, 15, 20, (100, '0'))])
  seen: list[Book] = []
  with pytest.raises(NetworkError):
    async with btc(shared).depth_stream(queue_size=10, overflow='fail') as stream:
      async for book in stream:
        seen.append(book)
  assert len(seen) == 1


async def test_the_diff_bridging_the_snapshot_is_applied(shared: Shared, fake: Any):
  """A first diff after one ending at or before the snapshot is applied, and the
  stream goes on chaining."""
  serve_book(fake, [diff(-5, 1, 5, (100, '0'), (99, '2')), diff(5, 6, 9, (98, '1'))])
  seen: list[Book] = []
  with pytest.raises(NetworkError):  # the fake stream ends: the upstream closed
    async with btc(shared).depth_stream(queue_size=10, overflow='fail') as stream:
      async for book in stream:
        seen.append(book)
  assert [[(e.price, e.qty) for e in b.bids] for b in seen] == [
    [(100, 1)],
    [(99, 2)],
    [(99, 2), (98, 1)],
  ]


def quote(ms: int, *, ask: tuple[int, int] = (101 * X18, 2 * X18)) -> Any:
  """A `best_bid_offer` push at `ms`: 1.5 bid at 100, and `ask` as venue integers."""
  return {
    'type': 'best_bid_offer',
    'timestamp': at(ms),
    'product_id': 2,
    'bid_price': 100 * X18,
    'bid_qty': 3 * X18 // 2,
    'ask_price': ask[0],
    'ask_qty': ask[1],
  }


def serve_feeds(fake: Any, *quotes: Any) -> list[str]:
  """Serve `quotes` on `best_bid_offer` and a snapshot with no diffs on the depth feed,
  both open until unsubscribed; returns the log of what was opened and closed."""
  log: list[str] = []

  def feed(name: str, rows: tuple[Any, ...]) -> Any:
    async def pushed() -> AsyncIterator[Any]:
      for row in rows:
        yield row
      await asyncio.Event().wait()

    async def unsubscribe():
      log.append(f'close {name}')

    async def subscribe(product_id: int) -> Stream[Any, Any, Any]:
      log.append(f'open {name} {product_id}')
      return Stream(reply=None, stream=pushed(), unsubscribe=unsubscribe)

    return subscribe

  serve_book(fake, [])
  fake.streams.book_depth = feed('depth', ())
  fake.streams.best_bid_offer = feed('quote', quotes)
  return log


@pytest.mark.parametrize('cls', [NadoPerpMarket, NadoSpotMarket])
async def test_one_level_reads_best_bid_offer(shared: Shared, fake: Any, cls: Any):
  """`levels=1` consumers share `best_bid_offer`, scaled from x18 and timed by the
  change, beside the diff-fed book every other `levels` reads."""
  log = serve_feeds(fake, quote(5))
  market = cls(shared=shared, symbol='X', product_id=2)
  async with (
    market.depth_stream(levels=1) as top,
    market.depth_stream(levels=1) as top_again,
    market.depth_stream(levels=2) as two,
    market.depth_stream() as full,
  ):
    streams = (top, top_again, two, full)
    books = await asyncio.gather(*(anext(aiter(s)) for s in streams))
  assert sorted(log) == ['close depth', 'close quote', 'open depth 2', 'open quote 2']
  assert [b.time for b in books] == [at(5), at(5), T0, T0]
  assert books[0] == books[1]
  assert books[0].bids == [Book.Entry(Decimal(100), Decimal('1.5'))]
  assert books[0].asks == [Book.Entry(Decimal(101), Decimal(2))]


async def test_zero_levels_still_reads_the_depth_feed(shared: Shared, fake: Any):
  """`levels=0` trims the depth feed to nothing, as before."""
  log = serve_feeds(fake, quote(5))
  async with btc(shared).depth_stream(levels=0) as books:
    book = await anext(aiter(books))
  assert (book.bids, book.asks) == ([], []) and log[0] == 'open depth 2'


async def test_one_level_empty_side(shared: Shared, fake: Any):
  """A side with quantity 0 is empty: its huge ask price never shows."""
  serve_feeds(fake, quote(5, ask=(EMPTY_SIDE_X18, 0)))
  async with btc(shared).depth_stream(levels=1) as books:
    book = await anext(aiter(books))
  assert len(book.bids) == 1 and book.asks == []


async def test_one_level_keeps_only_the_latest(shared: Shared, fake: Any):
  """The default delivery skips an unread book for a newer one, and counts it."""
  serve_feeds(fake, quote(5), quote(6))
  async with btc(shared).depth_stream(levels=1) as books:
    await asyncio.sleep(0.01)
    book = await anext(aiter(books))
    assert book.time == at(6) and skipped(books) == 1


async def test_isolated_only_markets_are_not_api_tradable(shared: Shared):
  """The SDK signs cross-margin orders only, which an `isolated_only` market refuses
  (reduce-only ones aside)."""
  shared.symbols['BTC-PERP']['isolated_only'] = True
  shared.symbols['KBTC']['isolated_only'] = True
  assert not (await btc(shared).rules()).api
  assert not (
    await NadoSpotMarket(shared=shared, symbol='KBTC', product_id=1).rules()
  ).api


async def test_perp_stats_per_settlement_and_missing_prices(shared: Shared, fake: Any):
  """Rates are the venue's 24-hour figures over 24; a market without prices is left
  out of a full read and raises when named."""
  from tribulnation.nado.market.exchanges import NadoPerpExchange
  from tribulnation.sdk.core import MissingData

  async def perp_prices(ids: list[int]) -> Any:
    assert sorted(ids) in ([4], [2, 4])
    return {
      '2': {
        'product_id': 2,
        'index_price_x18': 64000 * X18,
        'mark_price_x18': 64010 * X18,
      }
    }

  async def funding_rates(ids: list[int]) -> Any:
    return {'2': {'product_id': 2, 'funding_rate_x18': 24 * 10**12, 'update_time': T0}}

  async def all_products() -> Any:
    reply: dict[str, Any] = {
      'spot_products': [],
      'perp_products': [{'product_id': 2, 'state': {'open_interest': 3 * X18}}],
    }
    return reply

  fake.archive.perp_prices = perp_prices
  fake.archive.funding_rates = funding_rates
  fake.gateway.all_products = all_products
  exchange = NadoPerpExchange(shared=shared)
  out = await exchange.perp_stats()
  assert list(out) == ['BTC-PERP']
  s = out['BTC-PERP']
  assert (s.index, s.mark, s.funding, s.open_interest) == (
    Decimal(64000),
    Decimal(64010),
    Decimal('0.000001'),
    Decimal(3),
  )
  assert s.next_funding_time == datetime(2026, 11, 17, 11, tzinfo=timezone.utc)
  with pytest.raises(MissingData):
    await exchange.perp_stats(['ETH-PERP'])


@pytest.mark.parametrize(
  'cap,expected',
  [
    # 165M less both sides' 243.6034 BTC at 63,745.5.
    (
      165_000_000 * X18,
      RemainingPositionLimit(
        long=Decimal('149471379.4653'), short=Decimal('149471379.4653')
      ),
    ),
    (10_000_000 * X18, RemainingPositionLimit(long=Decimal(0), short=Decimal(0))),
    (None, RemainingPositionLimit()),
  ],
)
async def test_remaining_position_limit_is_the_open_interest_room(
  shared: Shared, fake: Any, cap: int | None, expected: RemainingPositionLimit
):
  """The notional cap less the gateway's open interest (both sides, base) at the mark,
  for both directions; floored at 0; `None` both ways when uncapped."""
  shared.symbols['BTC-PERP'] = symbol('BTC-PERP', 2, max_open_interest_x18=cap)
  shared.symbols['ETH-PERP'] = symbol('ETH-PERP', 4, max_open_interest_x18=cap)
  requested: list[list[int]] = []
  products: list[None] = []

  async def all_products() -> dict[str, Any]:
    """BTC-PERP's open interest (mainnet, 2026-11-17) beside another product's."""
    products.append(None)
    return {
      'perp_products': [
        {'product_id': 4, 'state': {'open_interest': str(10**6 * X18)}},
        {'product_id': 2, 'state': {'open_interest': str(2436034 * X18 // 10**4)}},
      ]
    }

  async def perp_prices(product_ids: list[int]) -> dict[str, Any]:
    """A round-ish mark for every product."""
    requested.append(product_ids)
    return {str(i): {'mark_price_x18': str(637455 * X18 // 10)} for i in product_ids}

  fake.gateway.all_products = all_products
  fake.archive.perp_prices = perp_prices
  btc = NadoPerpMarket(shared=shared, symbol='BTC-PERP', product_id=2)
  eth = NadoPerpMarket(shared=shared, symbol='ETH-PERP', product_id=4)
  limit, _ = await asyncio.gather(
    btc.remaining_position_limit(), eth.remaining_position_limit()
  )
  assert limit == expected
  if cap is None:
    assert requested == [] and products == []
  else:
    assert requested == [[2, 4]] and len(products) == 1
