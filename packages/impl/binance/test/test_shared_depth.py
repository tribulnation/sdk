"""Readers of one Binance feed share its subscription, which the client allows only once."""

import asyncio
from collections.abc import AsyncIterable, AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path

import pytest
from aiohttp import web
from typed_binance.spot.http.market.exchange_info import ExchangeInfoEndpoint
from typed_binance.spot.streams.book_ticker import BookTicker as SpotBookTicker
from typed_binance.spot.streams.partial_depth import PartialDepth as SpotPartialDepth
from typed_binance.usdm_futures.public_streams.book_ticker import (
  BookTicker as PerpBookTicker,
)
from typed_binance.usdm_futures.public_streams.partial_depth import (
  PartialDepth as PerpPartialDepth,
)
from typed_core.exceptions import NetworkError as TypedNetworkError
from typed_core.util import Stream, StreamManager
from typing_extensions import Any, TypeVar

from tribulnation.binance.market import BinanceMarket
from tribulnation.sdk.core import NetworkError, skipped
from tribulnation.sdk.gateway import Gateway, ProxySDK
from tribulnation.sdk.market import Market, TradingMarkets, TradingVenue

T = TypeVar('T')
MARKETS = ['binance:spot:BTCUSDT', 'binance:usdm:BTCUSDT']
TIME_MS = 1791370594322


async def soon(result: Awaitable[T]) -> T:
  """Fail, rather than hang, when nothing arrives."""
  return await asyncio.wait_for(result, 5)


async def until(condition: Any):
  """Wait until `condition()` holds."""

  async def poll():
    """Check it on every turn of the loop."""
    while not condition():
      await asyncio.sleep(0)

  await soon(poll())


class Connection:
  """Binance's streams: one subscription per channel, fed by `push`."""

  def __init__(self):
    self.open: dict[str, asyncio.Queue[Any]] = {}
    self.opened: list[tuple[str, bool]] = []
    """Each subscription made: its channel and `keep_latest`."""
    self.skips = 0
    """What an open `keep_latest` subscription says it skipped."""

  def install(self, monkeypatch: pytest.MonkeyPatch):
    """Route both exchanges' book streams to this fake."""

    def partial_depth(
      endpoint: object, symbol: str, *, levels: int, keep_latest: bool, **_: Any
    ) -> StreamManager:
      """Subscribe to the partial depth of `levels`."""
      return self.subscribe(f'{symbol}@depth{levels}', keep_latest)

    def book_ticker(
      endpoint: object, symbol: str, *, keep_latest: bool
    ) -> StreamManager:
      """Subscribe to the best bid and ask."""
      return self.subscribe(f'{symbol}@bookTicker', keep_latest)

    async def exchange_info(endpoint: object) -> dict[str, Any]:
      """List two spot symbols."""
      return {'symbols': [{'symbol': 'BTCUSDT'}, {'symbol': 'ETHUSDT'}]}

    monkeypatch.setattr(ExchangeInfoEndpoint, 'exchange_info', exchange_info)
    for depth in (SpotPartialDepth, PerpPartialDepth):
      monkeypatch.setattr(depth, 'partial_depth', partial_depth)
    for ticker in (SpotBookTicker, PerpBookTicker):
      monkeypatch.setattr(ticker, 'book_ticker', book_ticker)

  def subscribe(self, channel: str, keep_latest: bool) -> StreamManager:
    """One subscription, refused as the typed client does when the channel has one."""

    async def connect() -> Stream:
      """Open it."""
      if channel in self.open:
        raise RuntimeError(f'Already subscribed to channel "{channel}"')
      queue = self.open[channel] = asyncio.Queue[Any]()
      self.opened.append((channel, keep_latest))

      async def rows() -> AsyncIterator[Any]:
        """Yield what is pushed; an exception is raised."""
        while True:
          event = await queue.get()
          if isinstance(event, Exception):
            raise event
          yield event

      async def unsubscribe():
        """Free the channel."""
        del self.open[channel]

      return Stream(None, rows(), unsubscribe, skipped_count=lambda: self.skips)

    return StreamManager(connect=connect)

  def push(self, bid: int):
    """Push the same best bid on every open channel, ten levels deep on partial depth."""
    for channel, queue in self.open.items():
      if channel.endswith('@bookTicker'):
        queue.put_nowait(
          {'b': str(bid), 'B': '1', 'a': str(bid + 1), 'A': '1', 'T': TIME_MS}
        )
      else:
        bids = [(Decimal(bid - i), Decimal(1)) for i in range(10)]
        asks = [(Decimal(bid + 1 + i), Decimal(1)) for i in range(10)]
        queue.put_nowait(
          {'bids': bids, 'asks': asks, 'b': bids, 'a': asks, 'T': TIME_MS}
        )


class Root(TradingMarkets):
  """An SDK root with Binance only."""

  async def venues(self) -> list[str]:
    """List Binance."""
    return ['binance']

  async def venue(self, venue_id: str, /) -> TradingVenue:
    """Open Binance without credentials."""
    return BinanceMarket.new(public=True)


@pytest.fixture
def connection(monkeypatch: pytest.MonkeyPatch) -> Connection:
  """The fake streams, installed."""
  fake = Connection()
  fake.install(monkeypatch)
  return fake


@asynccontextmanager
async def direct(tmp_path: Path) -> AsyncIterator[TradingMarkets]:
  """The SDK itself."""
  yield Root()


@asynccontextmanager
async def through_gateway(tmp_path: Path) -> AsyncIterator[TradingMarkets]:
  """A client of a gateway serving the SDK."""
  app = web.Application()
  app.router.add_get('/', Gateway(Root()).handler)
  runner = web.AppRunner(app, shutdown_timeout=1.0)
  await runner.setup()
  await web.UnixSite(runner, str(tmp_path / 'gateway.sock')).start()
  try:
    async with ProxySDK.at(f'unix://{tmp_path}/gateway.sock') as sdk:
      yield sdk
  finally:
    await runner.cleanup()


@pytest.fixture(params=[direct, through_gateway])
async def sdk(
  request: pytest.FixtureRequest, connection: Connection, tmp_path: Path
) -> AsyncIterator[TradingMarkets]:
  """The SDK, used directly and through a gateway."""
  async with request.param(tmp_path) as sdk:
    yield sdk


@pytest.fixture(params=MARKETS)
async def market(request: pytest.FixtureRequest, sdk: TradingMarkets) -> Market:
  """A spot and a USD-M market."""
  return await sdk.market(request.param)


async def best_bid(books: AsyncIterable[Any]) -> Decimal:
  """The best bid of the next book or estimate."""
  return (await soon(anext(aiter(books)))).bids[0].price


async def all_see(connection: Connection, bid: int, *streams: AsyncIterable[Any]):
  """Push `bid` until every stream delivers it: a gateway's may open after we enter it."""

  async def pushing():
    """Push it again and again."""
    while True:
      connection.push(bid)
      await asyncio.sleep(0.01)

  async def see(books: AsyncIterable[Any]):
    """Read past what was pushed before."""
    while await best_bid(books) != bid:
      pass

  pushes = asyncio.create_task(pushing())
  try:
    await soon(asyncio.gather(*map(see, streams)))
  finally:
    pushes.cancel()


@pytest.mark.parametrize('levels', [1, None])
async def test_equal_streams_share_one_subscription(
  market: Market, connection: Connection, levels: int | None
):
  """Two equal streams read one subscription, and one goes on when the other closes."""
  async with market.depth_stream(levels=levels) as first:
    async with market.depth_stream(levels=levels) as second:
      await all_see(connection, 100, first, second)
    await all_see(connection, 101, first)
    assert len(connection.opened) == 1
  await until(lambda: not connection.open)


@pytest.mark.parametrize('levels', [1, None])
@pytest.mark.parametrize('estimate_first', [True, False])
async def test_estimate_beside_a_book_stream(
  market: Market, connection: Connection, levels: int | None, estimate_first: bool
):
  """An estimate and a stream of one of its feeds run together, whichever closes first."""
  depth = market.estimated_depth_stream()
  books = market.depth_stream(levels=levels)
  outer, inner = (depth, books) if estimate_first else (books, depth)
  async with outer as staying:
    async with inner as leaving:
      await all_see(connection, 100, staying, leaving)
    await all_see(connection, 101, staying)
  await until(lambda: not connection.open)
  assert sorted(connection.opened) == [
    ('btcusdt@bookTicker', True),
    ('btcusdt@depth20', True),
  ]


@pytest.mark.parametrize('market_id', MARKETS)
async def test_each_reader_has_its_own_trimmed_book(
  connection: Connection, market_id: str
):
  """Readers of one feed ask for different levels, and may change their books."""
  market = await Root().market(market_id)
  async with (
    market.depth_stream(levels=6) as six,
    market.depth_stream(levels=8) as eight,
  ):
    connection.push(100)
    small, large = await soon(anext(aiter(six))), await soon(anext(aiter(eight)))
  assert connection.opened == [('btcusdt@depth10', True)]
  assert (len(small.bids), len(large.bids)) == (6, 8)
  small.bids[0].qty = Decimal(9)
  assert large.bids[0].qty == 1


@pytest.mark.parametrize('market_id', MARKETS)
async def test_reader_of_every_book_reopens_without_keep_latest(
  connection: Connection, market_id: str
):
  """While one reader wants every book, the shared subscription drops none."""
  market = await Root().market(market_id)
  async with market.depth_stream() as newest:
    async with market.depth_stream(queue_size=10, overflow='fail') as every:
      connection.push(100)
      connection.push(101)
      assert [await best_bid(every), await best_bid(every)] == [100, 101]
      assert await best_bid(newest) == 101
  assert connection.opened == [('btcusdt@depth20', True), ('btcusdt@depth20', False)]


@pytest.mark.parametrize('market_id', MARKETS)
async def test_skipped_counts_from_each_readers_start(
  connection: Connection, market_id: str
):
  """A reader's `skipped` leaves out what the subscription skipped before it came."""
  market = await Root().market(market_id)
  async with market.depth_stream() as first:
    connection.skips = 4
    connection.push(100)
    assert await best_bid(first) == 100
    async with market.depth_stream() as second:
      connection.skips = 7
      connection.push(101)
      assert await best_bid(first) == await best_bid(second) == 101
      assert (skipped(first), skipped(second)) == (7, 3)


@pytest.mark.parametrize('market_id', MARKETS)
async def test_a_lost_connection_reaches_every_reader(
  connection: Connection, market_id: str
):
  """Every reader gets the SDK's error, and the feed can be read again."""
  market = await Root().market(market_id)
  async with market.depth_stream() as first, market.depth_stream() as second:
    connection.open['btcusdt@depth20'].put_nowait(TypedNetworkError('lost'))
    for books in (first, second):
      with pytest.raises(NetworkError):
        await best_bid(books)
  async with market.depth_stream() as again:
    connection.push(100)
    assert await best_bid(again) == 100


async def test_markets_do_not_share(monkeypatch: pytest.MonkeyPatch):
  """One symbol on both exchanges, and another symbol, are three subscriptions."""
  spot, perp = Connection(), Connection()
  spot.install(monkeypatch)

  def perp_depth(
    endpoint: object, symbol: str, *, levels: int, keep_latest: bool, **_: Any
  ) -> StreamManager:
    """Subscribe on the USD-M connection."""
    return perp.subscribe(f'{symbol}@depth{levels}', keep_latest)

  monkeypatch.setattr(PerpPartialDepth, 'partial_depth', perp_depth)
  venue = BinanceMarket.new(public=True)
  spots, perps = await venue.exchange('spot'), await venue.exchange('usdm')
  async with (
    (await spots.market('BTCUSDT')).depth_stream() as btc,
    (await perps.market('BTCUSDT')).depth_stream() as btc_perp,
    (await spots.market('ETHUSDT')).depth_stream() as eth,
  ):
    spot.push(100)
    perp.push(200)
    assert [await best_bid(books) for books in (btc, btc_perp, eth)] == [100, 200, 100]
  assert [channel for channel, _ in spot.opened] == [
    'btcusdt@depth20',
    'ethusdt@depth20',
  ]
  assert [channel for channel, _ in perp.opened] == ['btcusdt@depth20']
