from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path
from typing_extensions import Any, Sequence
import asyncio
import json
import os

import msgspec
import pytest
import pytest_asyncio
from aiohttp import web

from tribulnation.sdk.gateway import codec
from tribulnation.sdk.impl.accounts import VenueId
from tribulnation.sdk.gateway.proxy import ProxyMarket, ProxySDK
from tribulnation.sdk.gateway.server import Gateway
from tribulnation.sdk import (
  ApiError,
  AuthError,
  Error,
  LeverageNotSet,
  NetworkError,
  NotSupported,
  OpenInterestCapped,
  OrderNotFound,
  OrderRejected,
  PositionLimitExceeded,
)
from tribulnation.sdk.core import MissingData, PaginatedResponse, OverflowPolicy
from tribulnation.sdk.market import (
  Book,
  CancelAfter,
  Depth,
  Fees,
  NextFunding,
  PerpCollateral,
  FundingPayment,
  FundingRate,
  Hold,
  Market,
  Order,
  OrderResponse,
  OrderState,
  PerpMarket,
  PerpPosition,
  Position,
  RemainingPositionLimit,
  Funds,
  LeveragedMargin,
  Hold,
  Rules,
  Settings,
  Trade,
  TradingMarkets,
  VolumeQuota,
)
from tribulnation.sdk.market.types.book import reading_books_only
from tribulnation.sdk.market.exchange import PerpExchange
from tribulnation.sdk.market.venue import ExchangeDescription, TradingVenue


MARKET_ID = 'mock:perp:BTC-USD'
VENUE: VenueId = 'hyperliquid_testnet'
"""The venue every gateway-side mock object reports."""
ALIAS = 'hl'
"""An account key that differs from the venue (`VENUE`) it is configured with."""
ALIAS_MARKET_ID = f'{ALIAS}:perp:BTC-USD'
TIMEOUT = timedelta(seconds=0.3)
"""A client timeout short enough to wait for. Set it for the calls that outlast it only: on a
busy machine any other call can take longer."""


@dataclass
class MockState:
  depth_error: Exception | None = None
  place_order_error: Exception | None = None
  place_errors: dict[Decimal, Exception] = field(
    default_factory=dict[Decimal, Exception]
  )
  """What `place_order` raises, per order price."""
  cancel_errors: dict[str, Exception] = field(default_factory=dict[str, Exception])
  """What `cancel_order` raises, per order ID."""
  depth_stream_items: list[Book | Exception] = field(default_factory=list)
  depth_stream_wait: bool = False
  depth_stream_started: asyncio.Event = field(default_factory=asyncio.Event)
  depth_stream_unsubscribed: int = 0
  depth_stream_reads_only: list[bool] = field(default_factory=list[bool])
  """`reading_books_only` as each stream item was produced."""
  depth_settings: list[Settings] = field(default_factory=list[Settings])
  """The `settings` every `depth`/`depth_stream` call received, in call order."""
  depth_stream_levels: list[int | None] = field(default_factory=list[int | None])
  """The `levels` every `depth_stream` call received, in call order."""
  trades_settings: list[Settings] = field(default_factory=list[Settings])
  """The `settings` every `trades_stream` call received, in call order."""
  trades_stream_items: list[Trade] = field(default_factory=list[Trade])
  """What every `trades_stream` yields."""
  ttls: list[tuple[str, timedelta | None]] = field(
    default_factory=list[tuple[str, timedelta | None]]
  )
  """The `ttl` every account or snapshot read received, with the method, in call order."""
  leverage_set: list[Decimal] = field(default_factory=list[Decimal])
  """Every leverage `set_leverage` received, in call order."""
  leverage_error: Exception | None = None
  """What `leverage` raises, when set."""
  confirms: list[timedelta | None] = field(default_factory=list[timedelta | None])
  """The `confirm` every `place_order` call received, in call order."""
  order_state: OrderState | None = None
  """What `query_order` answers."""
  timer: CancelAfter | None = None
  """What `cancel_all_after` answers; `None` leaves the default (`NotSupported`)."""
  timer_afters: list[timedelta] = field(default_factory=list[timedelta])
  """The `after` every `cancel_all_after` call received, in call order."""
  quota: VolumeQuota | None = None
  """What the exchange's `volume_quota` answers."""


def book(price: str = '100') -> Book:
  p = Decimal(price)
  return Book(
    bids=[Book.Entry(price=p - Decimal('1'), qty=Decimal('2'))],
    asks=[Book.Entry(price=p + Decimal('1'), qty=Decimal('3'))],
  )


def rules() -> Rules:
  return Rules(
    fee_asset='USD',
    tick_size=Decimal('0.5'),
    step_size=Decimal('0.001'),
    fees=Fees.symmetric(maker=Decimal('0.0001'), taker=Decimal('0.0005')),
    api=True,
  )


@dataclass
class MockMarket(PerpMarket):
  state: MockState

  @property
  def venue_id(self) -> VenueId:
    return VENUE

  @property
  def account_id(self) -> str:
    return 'mock'

  @property
  def exchange_id(self) -> str:
    return 'perp'

  @property
  def market_id(self) -> str:
    return 'BTC-USD'

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    self.state.depth_settings.append(settings)
    if self.state.depth_error is not None:
      raise self.state.depth_error
    b = book()
    return b.limit(levels) if levels is not None else b

  @asynccontextmanager
  async def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ):
    self.state.depth_settings.append(settings)
    self.state.depth_stream_levels.append(levels)
    source = settings.get('hyperliquid', {}).get('depth_source')
    items = (
      self.state.depth_stream_items
      if source is None
      else [book('200')] * len(self.state.depth_stream_items)
    )

    async def gen() -> AsyncIterator[Book]:
      self.state.depth_stream_started.set()
      for item in items:
        self.state.depth_stream_reads_only.append(reading_books_only.get())
        if isinstance(item, Exception):
          raise item
        yield item.limit(levels) if levels is not None else item
      if self.state.depth_stream_wait:
        await asyncio.Event().wait()

    try:
      yield gen()
    finally:
      self.state.depth_stream_unsubscribed += 1

  async def rules(self, *, refetch: bool = False) -> Rules:
    return rules()

  async def fees(self, *, refetch: bool = False) -> Fees:
    """Provide account rates distinct from the public schedule."""
    return Fees(
      maker_buy=Decimal('0.001'),
      maker_sell=Decimal('0.002'),
      taker_buy=Decimal('0.003'),
      taker_sell=Decimal('0.004'),
    )

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """Report a fresh setting distinct from a shared one."""
    self.state.ttls.append(('leverage', ttl))
    if self.state.leverage_error is not None:
      raise self.state.leverage_error
    return Decimal('4') if ttl is None else Decimal('5')

  async def set_leverage(self, leverage: Decimal):
    """Record the setting."""
    self.state.leverage_set.append(leverage)

  def candles(self, interval, start, end):
    """Provide an empty fixture candle window."""

    async def pages():
      """Yield one empty historical page."""
      yield []

    return PaginatedResponse(pages())

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Provide a cross-margin collateral fixture."""
    self.state.ttls.append(('perp_collateral', ttl))
    return PerpCollateral(
      equity=Decimal(100),
      free_collateral=Decimal(80),
      initial_margin=Decimal(20),
      maintenance_margin=Decimal(10),
      leverage=Decimal(2),
      margin_mode='cross',
    )

  async def open_orders(self) -> Sequence[OrderState]:
    return []

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    async def gen() -> AsyncIterator[Sequence[Trade]]:
      yield []

    return PaginatedResponse(gen())

  @asynccontextmanager
  async def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ):
    self.state.trades_settings.append(settings)
    items = list(self.state.trades_stream_items)

    async def gen() -> AsyncIterator[Trade]:
      for item in items:
        yield item

    yield gen()

  async def position(self, *, ttl: timedelta | None = None) -> Position:
    self.state.ttls.append(('position', ttl))
    return Position()

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    self.state.ttls.append(('available_notional', ttl))
    return Decimal('1000')

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = None
  ) -> RemainingPositionLimit:
    self.state.ttls.append(('remaining_position_limit', ttl))
    return RemainingPositionLimit(long=Decimal('250'), short=None)

  async def margin_mark(self, *, ttl: timedelta | None) -> Decimal:
    self.state.ttls.append(('margin_mark', ttl))
    return Decimal('50')

  async def collateral_id(self) -> str:
    return 'mock:perp'

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    self.state.confirms.append(confirm)
    if self.state.place_order_error is not None:
      raise self.state.place_order_error
    if (error := self.state.place_errors.get(Decimal(order['price']))) is not None:
      raise error
    if confirm is not None and (state := self.state.order_state) is not None:
      return OrderResponse(id='order-1', filled_qty=abs(state.filled_qty))
    else:
      return OrderResponse(id='order-1', filled_qty=Decimal('0.5'))

  async def query_order(self, id: str) -> OrderState | None:
    return self.state.order_state

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    if (error := self.state.cancel_errors.get(id)) is not None:
      raise error
    return {'cancelled': id}

  async def cancel_all_after(self, after: timedelta) -> CancelAfter:
    """Record the call; answer the configured timer, else the default's `NotSupported`."""
    self.state.timer_afters.append(after)
    if self.state.timer is None:
      return await super().cancel_all_after(after)
    else:
      return self.state.timer

  async def index(self, *, settings: Settings = {}) -> Decimal:
    return Decimal('100')

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    self.state.ttls.append(('next_funding', ttl))
    return NextFunding(
      rate=Decimal('0.001'),
      time=datetime.now(timezone.utc),
      interval=timedelta(hours=1),
    )

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    async def gen() -> AsyncIterator[Sequence[FundingRate]]:
      yield []

    return PaginatedResponse(gen())

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    async def gen() -> AsyncIterator[Sequence[FundingPayment]]:
      yield []

    return PaginatedResponse(gen())

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    self.state.ttls.append(('perp_position', ttl))
    return PerpPosition(
      size=Decimal('-3'), entry_price=Decimal('0.31'), liquidation_price=Decimal('0.4')
    )


@dataclass
class MockExchange(PerpExchange):
  state: MockState

  async def tickers(self, markets=None, *, settings={}, ttl: timedelta | None = None):
    """Provide an empty bulk ticker snapshot."""
    self.state.ttls.append(('tickers', ttl))
    return {}

  async def perp_stats(
    self, markets=None, *, settings={}, ttl: timedelta | None = None
  ):
    """Provide an empty bulk statistics snapshot."""
    self.state.ttls.append(('perp_stats', ttl))
    return {}

  async def volume_quota(self, *, ttl: timedelta | None = None):
    """Answer the state's quota, recording the `ttl`."""
    self.state.ttls.append(('volume_quota', ttl))
    return self.state.quota

  async def perp_collateral(
    self, market_id: str | None = None, *, ttl: timedelta | None = None
  ):
    """Provide the exchange bucket used by the mock market."""
    return await MockMarket(self.state).perp_collateral(ttl=ttl)

  @property
  def venue_id(self) -> VenueId:
    return VENUE

  @property
  def account_id(self) -> str:
    return 'mock'

  @property
  def exchange_id(self) -> str:
    return 'perp'

  async def market(self, market_id: str, /) -> PerpMarket:
    assert market_id == 'BTC-USD'
    return MockMarket(self.state)

  async def markets(self) -> Sequence[str]:
    return ['BTC-USD']


@dataclass
class MockVenue(TradingVenue):
  state: MockState

  @property
  def venue_id(self) -> VenueId:
    return VENUE

  @property
  def account_id(self) -> str:
    return 'mock'

  async def exchange(self, exchange_id: str, /) -> MockExchange:
    assert exchange_id == 'perp'
    return MockExchange(self.state)

  async def perp_exchange(self, exchange_id: str, /) -> MockExchange:
    return await self.exchange(exchange_id)

  async def exchanges(self) -> Sequence[ExchangeDescription]:
    return [{'id': 'perp', 'type': 'perp', 'name': 'Perpetuals'}]


@dataclass
class MockSDK(TradingMarkets):
  state: MockState

  async def venues(self) -> Sequence[str]:
    return ['mock', ALIAS]

  async def venue(self, id: str, /) -> TradingVenue:
    if id not in ('mock', ALIAS):
      raise ValueError(f'No account found for venue id: {id}')
    return MockVenue(self.state)


class FakeWebSocket:
  closed = False

  def __init__(self):
    self.sent: list[codec.ServerMsg] = []

  async def send_bytes(self, data: bytes) -> None:
    self.sent.append(codec.decode_server(data))


@dataclass
class WaitingMarket(MockMarket):
  started: asyncio.Event = field(default_factory=asyncio.Event)

  @asynccontextmanager
  async def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ):
    async def gen() -> AsyncIterator[Book]:
      self.started.set()
      await asyncio.Event().wait()
      yield book().limit(levels) if levels is not None else book()

    yield gen()


class WaitingGateway(Gateway):
  def __init__(self, sdk: TradingMarkets, market: WaitingMarket):
    super().__init__(sdk)
    self.market = market

  async def _market(self, market_id: str) -> PerpMarket:
    assert market_id == MARKET_ID
    return self.market


@pytest_asyncio.fixture
async def mock_state() -> MockState:
  return MockState()


@pytest_asyncio.fixture
async def gateway_url(mock_state: MockState, tmp_path: Path) -> AsyncIterator[str]:
  socket_path = tmp_path / 'gateway.sock'
  gateway = Gateway(MockSDK(mock_state))  # type: ignore[arg-type]
  app = web.Application()
  app.router.add_get('/', gateway.handler)

  runner = web.AppRunner(app, shutdown_timeout=1.0)
  await runner.setup()
  await web.UnixSite(runner, str(socket_path)).start()
  try:
    yield f'unix://{socket_path}'
  finally:
    await runner.cleanup()
    try:
      os.unlink(socket_path)
    except FileNotFoundError:
      pass


@pytest_asyncio.fixture
async def sdk(gateway_url: str) -> AsyncIterator[ProxySDK]:
  async with ProxySDK.at(gateway_url) as proxy:
    yield proxy


@pytest.mark.asyncio
async def test_unary_success_routes_through_gateway(sdk: ProxySDK) -> None:
  assert await sdk.venues() == ['mock', ALIAS]
  venue = await sdk.venue('mock')
  assert await venue.exchanges() == [
    {'id': 'perp', 'type': 'perp', 'name': 'Perpetuals'}
  ]

  market = await sdk.perp_market(MARKET_ID)
  b = await market.depth(levels=1)

  assert b.best_bid.price == Decimal('99')
  assert b.best_ask.price == Decimal('101')


@pytest.mark.asyncio
async def test_unary_error_raises_and_clears_pending(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  mock_state.depth_error = ApiError('depth boom')
  market = await sdk.perp_market(MARKET_ID)

  with pytest.raises(ApiError, match='depth boom'):
    await market.depth()

  ctx = await sdk._conn.ctx
  assert ctx.pending == {}


@pytest.mark.asyncio
async def test_depth_stream_clean_completion(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  mock_state.depth_stream_items = [book('100'), book('110')]
  market = await sdk.perp_market(MARKET_ID)

  async with market.depth_stream(queue_size=10, overflow='fail') as stream:
    received = [item async for item in stream]

  assert [b.best_bid.price for b in received] == [Decimal('99'), Decimal('109')]
  assert mock_state.depth_stream_unsubscribed == 1
  # The gateway only encodes the books, so it reads them without copying.
  assert mock_state.depth_stream_reads_only == [True, True]
  assert not reading_books_only.get()
  ctx = await sdk._conn.ctx
  assert ctx.subs == {}


@pytest.mark.asyncio
async def test_estimated_depth_stream_is_combined_by_the_gateway(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """The estimate arrives as a `Depth`, from both of the gateway-side market's feeds, which
  the client doesn't know of. Leaving it frees them."""
  now = datetime.now(timezone.utc)
  mock_state.depth_stream_items = [replace(book('100'), time=now)]
  mock_state.depth_stream_wait = True
  market = await sdk.perp_market(MARKET_ID)

  async with market.estimated_depth_stream() as stream:
    depth = await asyncio.wait_for(anext(aiter(stream)), timeout=1)

  assert isinstance(depth, Depth)
  assert (depth.bids[0].price, depth.asks[0].price) == (99, 101)
  assert depth.buy_quote(qty=depth.asks[0].qty) == Depth.Quote(Decimal(101), now)
  async with asyncio.timeout(1):
    while mock_state.depth_stream_unsubscribed < 2:
      await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_estimated_depth_stream_failure_reaches_the_client(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """A feed failing on the gateway raises its error on the client."""
  mock_state.depth_stream_items = [NetworkError('feed boom')]
  market = await sdk.perp_market(MARKET_ID)
  with pytest.raises(NetworkError, match='feed boom'):
    async with market.estimated_depth_stream() as stream:
      await asyncio.wait_for(anext(aiter(stream)), timeout=1)


@pytest.mark.parametrize(
  'msg',
  [
    codec.DepthReq(id='d', market_id=MARKET_ID, levels=1),
    codec.DepthReq(
      id='d', market_id=MARKET_ID, settings={'hyperliquid': {'depth_source': 'bbo'}}
    ),
    codec.DepthStreamReq(id='s', market_id=MARKET_ID),
    codec.DepthStreamReq(
      id='s',
      market_id=MARKET_ID,
      levels=3,
      settings={'hyperliquid': {'depth_source': 'fast'}},
    ),
  ],
)
def test_depth_requests_roundtrip_settings(
  msg: codec.DepthReq | codec.DepthStreamReq,
) -> None:
  """Depth requests carry `settings` through the codec, empty by default."""
  assert codec.decode_client(codec.encode_client(msg)) == msg


@pytest.mark.parametrize('tag', ['depth', 'depth_stream'])
def test_depth_frames_without_settings_decode(tag: str) -> None:
  """Frames from clients that predate depth `settings` decode to empty settings."""
  frame = f'{{"tag": "{tag}", "id": "x", "market_id": "{MARKET_ID}"}}'
  msg = codec.decode_client(frame)
  assert isinstance(msg, codec.DepthReq | codec.DepthStreamReq)
  assert msg.settings == {}


@pytest.mark.parametrize(
  'msg',
  [
    codec.TradesStreamReq(id='t', market_id=MARKET_ID),
    codec.TradesStreamReq(
      id='t',
      market_id=MARKET_ID,
      queue_size=10,
      settings={'dydx': {'trades_source': 'fastest'}},
    ),
  ],
)
def test_trades_stream_request_roundtrips_settings(msg: codec.TradesStreamReq) -> None:
  """Trades stream requests carry `settings` through the codec, empty by default."""
  assert codec.decode_client(codec.encode_client(msg)) == msg


def test_trades_stream_frame_without_settings_decodes() -> None:
  """Frames from clients that predate trades `settings` decode to empty settings."""
  frame = f'{{"tag": "trades_stream", "id": "x", "market_id": "{MARKET_ID}"}}'
  msg = codec.decode_client(frame)
  assert isinstance(msg, codec.TradesStreamReq)
  assert msg.settings == {}


TIMED_TRADE = Trade(
  id='t1',
  price=Decimal('100'),
  qty=Decimal('1'),
  time=datetime(2026, 10, 9, tzinfo=timezone.utc),
  maker=True,
)
"""A fill with the venue's execution time."""
UNTIMED_TRADE = Trade(
  id='10:fill:0',
  price=Decimal('100'),
  qty=Decimal('-1'),
  time=None,
  maker=False,
  details={'source': 'node', 'height': 10},
)
"""A fill whose feed reports no execution time, like a dYdX full-node fill."""


@pytest.mark.parametrize(
  'msg',
  [
    codec.TradesDataMsg(id='t', trade=TIMED_TRADE),
    codec.TradesDataMsg(id='t', trade=UNTIMED_TRADE),
    codec.TradesHistoryResp(id='h', trades=[TIMED_TRADE, UNTIMED_TRADE]),
  ],
)
def test_trades_roundtrip_with_and_without_time(
  msg: codec.TradesDataMsg | codec.TradesHistoryResp,
) -> None:
  """Trades keep their `time`, including `None`, through the codec."""
  decoded = codec.decode_server(codec.encode_server(msg))
  if isinstance(msg, codec.TradesHistoryResp):
    assert isinstance(decoded, codec.TradesHistoryResp)
    assert list(decoded.trades) == list(msg.trades)
  else:
    assert decoded == msg


@pytest.mark.asyncio
async def test_untimed_trades_stream_through_gateway(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """A trade without `time` reaches the proxy client with `time=None`."""
  mock_state.trades_stream_items = [UNTIMED_TRADE, TIMED_TRADE]
  market = await sdk.perp_market(MARKET_ID)

  async with market.trades_stream() as stream:
    got = [item async for item in stream]

  assert got == [UNTIMED_TRADE, TIMED_TRADE]


@pytest.mark.asyncio
async def test_trades_stream_settings_pass_through_gateway(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """`trades_stream` settings reach the gateway-side market unchanged."""
  settings: Settings = {'dydx': {'trades_source': 'node'}}
  market = await sdk.perp_market(MARKET_ID)

  async with market.trades_stream() as stream:
    [item async for item in stream]
  async with market.trades_stream(settings=settings) as stream:
    [item async for item in stream]

  assert mock_state.trades_settings == [{}, settings]


@pytest.mark.asyncio
async def test_depth_settings_pass_through_gateway(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """`levels` and settings reach the gateway-side market unchanged, unset ones as unset."""
  settings: Settings = {'hyperliquid': {'depth_source': 'bbo'}}
  mock_state.depth_stream_items = [book('100')]
  market = await sdk.perp_market(MARKET_ID)

  await market.depth()
  await market.depth(settings=settings)
  async with market.depth_stream(settings=settings) as stream:
    [item async for item in stream]
  async with market.depth_stream(levels=1) as stream:
    [item async for item in stream]

  assert mock_state.depth_settings == [{}, settings, settings, {}]
  assert mock_state.depth_stream_levels == [None, 1]


@pytest.mark.asyncio
async def test_depth_streams_with_different_settings_are_independent(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """Two streams on one market with different settings are separate subscriptions."""
  mock_state.depth_stream_items = [book('100'), book('110')]
  mock_state.depth_stream_wait = True
  market = await sdk.perp_market(MARKET_ID)

  async with (
    market.depth_stream(queue_size=10, overflow='fail') as default,
    market.depth_stream(
      queue_size=10,
      overflow='fail',
      settings={'hyperliquid': {'depth_source': 'bbo'}},
    ) as bbo,
  ):
    default_items, bbo_items = aiter(default), aiter(bbo)
    default_prices = [(await anext(default_items)).best_bid.price for _ in range(2)]
    bbo_prices = [(await anext(bbo_items)).best_bid.price for _ in range(2)]
    assert len((await sdk._conn.ctx).subs) == 2

  assert default_prices == [Decimal('99'), Decimal('109')]
  assert bbo_prices == [Decimal('199'), Decimal('199')]
  assert (await sdk._conn.ctx).subs == {}


@pytest.mark.asyncio
async def test_depth_stream_failure_raises_without_background_task_error(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  event_loop = asyncio.get_running_loop()
  loop_errors: list[dict[str, object]] = []
  previous_handler = event_loop.get_exception_handler()
  event_loop.set_exception_handler(lambda loop, context: loop_errors.append(context))
  mock_state.depth_stream_items = [book('100'), NetworkError('stream boom')]
  market = await sdk.perp_market(MARKET_ID)

  try:
    async with market.depth_stream() as stream:
      items = aiter(stream)

      first = await anext(items)
      assert first.best_bid.price == Decimal('99')
      with pytest.raises(NetworkError, match='stream boom'):
        await anext(items)

    assert mock_state.depth_stream_unsubscribed == 1
    assert not loop_errors
  finally:
    event_loop.set_exception_handler(previous_handler)


@pytest.mark.asyncio
async def test_depth_stream_unsubscribe_clears_server_subscription(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  mock_state.depth_stream_items = [book('100')]
  mock_state.depth_stream_wait = True
  market = await sdk.perp_market(MARKET_ID)

  async with market.depth_stream() as stream:
    items = aiter(stream)
    assert (await anext(items)).best_bid.price == Decimal('99')
    # exiting the `async with` block below unsubscribes

  await asyncio.wait_for(mock_state.depth_stream_started.wait(), timeout=1)
  for _ in range(10):
    if mock_state.depth_stream_unsubscribed:
      break
    await asyncio.sleep(0)

  assert mock_state.depth_stream_unsubscribed == 1
  ctx = await sdk._conn.ctx
  assert ctx.subs == {}


@pytest.mark.asyncio
async def test_stream_and_unary_call_multiplex_on_one_connection(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  mock_state.depth_stream_items = [book('120')]
  market = await sdk.perp_market(MARKET_ID)

  async with market.depth_stream() as stream:
    depth_task = asyncio.create_task(market.depth())
    stream_item = await anext(aiter(stream))
    unary_book = await depth_task

  assert stream_item.best_bid.price == Decimal('119')
  assert unary_book.best_bid.price == Decimal('99')


@pytest.mark.asyncio
async def test_connection_reconnects_after_recv_loop_dies(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  market = await sdk.perp_market(MARKET_ID)
  assert (await market.depth()).best_bid.price == Decimal('99')

  ctx = await sdk._conn.ctx
  ctx.recv_task.cancel()
  with pytest.raises(asyncio.CancelledError):
    await ctx.recv_task

  assert sdk._conn._ctx is None

  assert (await market.depth()).best_bid.price == Decimal('99')
  new_ctx = await sdk._conn.ctx
  assert new_ctx is not ctx


def sdk_errors(cls: type[Error] = Error) -> list[Error]:
  """One of every SDK error, found by its base class: a new one is tested by itself."""
  if cls is MissingData:
    error = MissingData('no bid', market_id='BTC-USD', field='bid')
  else:
    error = cls('boom')
  subclasses = [c for c in cls.__subclasses__() if c.__module__ == Error.__module__]
  return [error, *(e for c in subclasses for e in sdk_errors(c))]


@pytest.mark.asyncio
@pytest.mark.parametrize('error', sdk_errors(), ids=lambda e: type(e).__name__)
async def test_every_sdk_error_survives_the_gateway(
  sdk: ProxySDK, mock_state: MockState, error: Error
) -> None:
  """From a call, a stream and a batch entry: same class, message and attributes."""
  mock_state.depth_error = error
  mock_state.depth_stream_items = [error]
  mock_state.place_errors = {Decimal('100'): error}
  market = await sdk.perp_market(MARKET_ID)
  order: Order = {'type': 'LIMIT', 'qty': Decimal('1'), 'price': Decimal('100')}

  with pytest.raises(Error) as call:
    await market.depth()
  with pytest.raises(Error) as stream:
    async with market.depth_stream() as books:
      async for _ in books:
        pass
  [entry] = await market.replace_orders([('live', order)])

  for received in (call.value, stream.value, entry):
    assert isinstance(received, Error)
    assert type(received) is type(error)
    assert received.args == error.args
    assert vars(received) == vars(error)


@pytest.mark.asyncio
async def test_order_rejected_survives_gateway(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  mock_state.place_order_error = OrderRejected('could not immediately match')
  market = await sdk.perp_market(MARKET_ID)
  order: Order = {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('100')}

  with pytest.raises(OrderRejected, match='could not immediately match'):
    await market.place_order(order)


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [PositionLimitExceeded, OpenInterestCapped])
async def test_position_limit_refusals_survive_gateway(
  sdk: ProxySDK, mock_state: MockState, error: type[OrderRejected]
) -> None:
  """A limit refusal keeps its class through the gateway, and is still an `OrderRejected`."""
  mock_state.place_order_error = error('limit')
  market = await sdk.perp_market(MARKET_ID)
  order: Order = {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('100')}

  with pytest.raises(error) as raised:
    await market.place_order(order)

  assert type(raised.value) is error and isinstance(raised.value, OrderRejected)


@pytest.mark.asyncio
async def test_cancel_all_after_through_gateway(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """The timer crosses the gateway with its deadline and bounds; `after` reaches the market."""
  deadline = datetime(2026, 12, 14, 12, 0, 30, 250000, tzinfo=timezone.utc)
  mock_state.timer = CancelAfter(
    scope='account',
    deadline=deadline,
    min_after=timedelta(seconds=5),
    max_after=None,
  )
  market = await sdk.perp_market(MARKET_ID)

  after = timedelta(seconds=30, milliseconds=500)
  assert await market.cancel_all_after(after) == mock_state.timer
  assert mock_state.timer_afters == [after]


@pytest.mark.asyncio
async def test_cancel_all_after_not_supported_survives_gateway(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """A market without a timer raises `NotSupported` through the gateway, as it does locally."""
  market = await sdk.perp_market(MARKET_ID)

  with pytest.raises(NotSupported, match='Cancel-all timer is not supported'):
    await market.cancel_all_after(timedelta(seconds=30))


@pytest.mark.asyncio
async def test_a_request_without_reply_raises_network_error(
  gateway_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
  """Any request gives up after the client's timeout, sent once and not left pending."""
  afters: list[timedelta] = []

  async def hang(self: MockMarket, after: timedelta) -> CancelAfter:
    """Never answer."""
    afters.append(after)
    await asyncio.Event().wait()
    raise AssertionError

  monkeypatch.setattr(MockMarket, 'cancel_all_after', hang)
  async with ProxySDK.at(gateway_url) as sdk:
    market = await sdk.perp_market(MARKET_ID)
    with monkeypatch.context() as patch:
      patch.setattr(sdk._conn, 'timeout', TIMEOUT)
      with pytest.raises(NetworkError, match='cancel_all_after.*outcome is unknown'):
        await market.cancel_all_after(timedelta(seconds=30))
    assert (await sdk._conn.ctx).pending == {}
    assert await market.index() == Decimal('100')
  assert afters == [timedelta(seconds=30)]


@pytest.mark.asyncio
async def test_confirm_is_added_to_the_timeout(
  gateway_url: str, mock_state: MockState, monkeypatch: pytest.MonkeyPatch
) -> None:
  """A slow order times out alone, and is waited for when `confirm` leaves room."""
  place_order = MockMarket.place_order

  async def slow(
    self: MockMarket,
    order: Order,
    *,
    settings: Settings = {},
    confirm: timedelta | None = None,
  ) -> OrderResponse:
    """Place, and answer after the client's timeout."""
    response = await place_order(self, order, settings=settings, confirm=confirm)
    await asyncio.sleep(2 * TIMEOUT.total_seconds())
    return response

  monkeypatch.setattr(MockMarket, 'place_order', slow)
  order: Order = {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('100')}
  async with ProxySDK.at(gateway_url) as sdk:
    market = await sdk.perp_market(MARKET_ID)
    monkeypatch.setattr(sdk._conn, 'timeout', TIMEOUT)
    with pytest.raises(NetworkError, match='place_order.*outcome is unknown'):
      await market.place_order(order)
    assert await market.place_order(order, confirm=timedelta(seconds=30))
  assert mock_state.confirms == [None, timedelta(seconds=30)]


@pytest.mark.asyncio
async def test_an_open_stream_is_not_timed(
  gateway_url: str, mock_state: MockState, monkeypatch: pytest.MonkeyPatch
) -> None:
  """A stream quiet for longer than the timeout stays open."""
  mock_state.depth_stream_items = [book('100')]
  mock_state.depth_stream_wait = True
  async with ProxySDK.at(gateway_url) as sdk:
    market = await sdk.perp_market(MARKET_ID)
    monkeypatch.setattr(sdk._conn, 'timeout', TIMEOUT)
    async with market.depth_stream() as stream:
      items = aiter(stream)
      assert await anext(items) == book('100')
      with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(anext(items), 2 * TIMEOUT.total_seconds())


@pytest.mark.asyncio
async def test_a_stream_that_overflows_is_still_cancelled(
  gateway_url: str, mock_state: MockState
) -> None:
  """A consumer that falls behind leaves no stream running in the gateway."""
  mock_state.depth_stream_items = [book('100')] * 5
  mock_state.depth_stream_wait = True
  async with ProxySDK.at(gateway_url) as sdk:
    market = await sdk.perp_market(MARKET_ID)
    with pytest.raises(NetworkError, match='fell behind'):
      async with market.depth_stream(queue_size=1, overflow='fail') as stream:
        await asyncio.sleep(0.1)
        async for _ in stream:
          pass
    await market.index()
    assert mock_state.depth_stream_unsubscribed == 1


@pytest.mark.asyncio
async def test_a_lost_connection_raises_without_reconnecting(tmp_path: Path) -> None:
  """A stream and an order whose connection dropped report it, and are not sent again."""
  order: Order = {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('100')}
  connections = 0

  async def drop(request: web.Request) -> web.WebSocketResponse:
    """Take one request, then hang up."""
    nonlocal connections
    connections += 1
    ws = web.WebSocketResponse(protocols=(codec.PROTOCOL,))
    await ws.prepare(request)
    await ws.receive()
    await ws.close()
    return ws

  app = web.Application()
  app.router.add_get('/', drop)
  runner = web.AppRunner(app, shutdown_timeout=1.0)
  await runner.setup()
  path = tmp_path / 'drop.sock'
  await web.UnixSite(runner, str(path)).start()
  try:
    async with ProxySDK.at(f'unix://{path}') as sdk:
      market = ProxyMarket(sdk._conn, 'mock', 'perp', 'BTC-USD', VENUE)
      with pytest.raises(NetworkError, match='dropped'):
        async with market.depth_stream() as stream:
          async for _ in stream:
            pass
      with pytest.raises(NetworkError, match='dropped.*unknown'):
        await market.place_order(order)
  finally:
    await runner.cleanup()
  assert connections == 2


@pytest.mark.asyncio
async def test_an_order_on_a_connection_that_just_dropped(sdk: ProxySDK) -> None:
  """Dropped but not yet noticed: the outcome is unknown. Later calls reconnect."""
  market = await sdk.market(MARKET_ID)
  ctx = await sdk._conn.ctx
  order: Order = {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('100')}
  ctx.ws._writer.transport.close()
  with pytest.raises(NetworkError, match='place_order: its outcome is unknown'):
    await market.place_order(order)
  await ctx.recv_task
  assert (await market.depth()).best_bid.price == Decimal('99')


@pytest.mark.asyncio
async def test_a_connection_that_drops_during_a_send(tmp_path: Path) -> None:
  """A gateway that stops reading and then dies: the order may have arrived."""

  async def stall(request: web.Request) -> web.WebSocketResponse:
    """Stop reading, let the client's buffer fill, then die."""
    ws = web.WebSocketResponse(protocols=(codec.PROTOCOL,))
    await ws.prepare(request)
    assert isinstance(request.transport, asyncio.Transport)
    request.transport.pause_reading()
    await asyncio.sleep(0.2)
    request.transport.abort()
    return ws

  app = web.Application()
  app.router.add_get('/', stall)
  runner = web.AppRunner(app, shutdown_timeout=1.0)
  await runner.setup()
  path = tmp_path / 'stall.sock'
  await web.UnixSite(runner, str(path)).start()
  order: Order = {
    'type': 'MARKET',
    'qty': Decimal('1'),
    'price': Decimal('100'),
    'client_order_id': 'x' * 8_000_000,
  }
  try:
    async with ProxySDK.at(f'unix://{path}') as sdk:
      market = ProxyMarket(sdk._conn, 'mock', 'perp', 'BTC-USD', VENUE)
      with pytest.raises(NetworkError, match='place_order: its outcome is unknown'):
        await market.place_order(order)
  finally:
    await runner.cleanup()


@pytest.mark.asyncio
async def test_a_gateway_that_cannot_be_reached(tmp_path: Path) -> None:
  """Entering `ProxySDK.at` says that nothing was sent."""
  with pytest.raises(NetworkError, match='Cannot reach.*nothing was sent'):
    async with ProxySDK.at(f'unix://{tmp_path / "missing.sock"}'):
      pass


@pytest.mark.asyncio
async def test_a_gateway_that_never_connects_times_out(tmp_path: Path) -> None:
  """Entering, requests and streams give up on a socket that accepts and says nothing;
  without a timeout they wait."""
  path = tmp_path / 'silent.sock'

  async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    """Read until the client hangs up, answering nothing."""
    await reader.read()
    writer.close()

  async with await asyncio.start_unix_server(silent, path):
    sdk = ProxySDK.at(f'unix://{path}', timeout=TIMEOUT)
    with pytest.raises(NetworkError, match='connection'):
      async with sdk:
        pass
    with pytest.raises(NetworkError, match='venues'):
      await sdk.venues()
    market = ProxyMarket(sdk._conn, 'mock', 'perp', 'BTC-USD', VENUE)
    with pytest.raises(NetworkError, match='depth_stream'):
      async with market.depth_stream():
        pass
    with pytest.raises(asyncio.TimeoutError):
      patient = ProxySDK.at(f'unix://{path}', timeout=None)
      await asyncio.wait_for(patient.venues(), 2 * TIMEOUT.total_seconds())


@pytest.mark.asyncio
async def test_volume_quota_through_gateway(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """The quota crosses the gateway whole, addressed to the exchange, with its `ttl`."""
  mock_state.quota = VolumeQuota(
    remaining=10_400,
    observed_at=datetime(2026, 12, 15, 12, 0, 0, 250000, tzinfo=timezone.utc),
    cap=12_345,
    used=1_945,
    volume=Decimal('2345.123456789'),
  )
  sent = record_calls(sdk)
  exchange = await sdk.exchange(f'{ALIAS}:perp')

  assert await exchange.volume_quota(ttl=timedelta(seconds=30)) == mock_state.quota
  assert mock_state.ttls == [('volume_quota', timedelta(seconds=30))]
  assert [
    (r.account_id, r.exchange_id) for r in sent if isinstance(r, codec.VolumeQuotaReq)
  ] == [(ALIAS, 'perp')]


@pytest.mark.asyncio
async def test_no_volume_quota_crosses_the_gateway_as_none(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """An account without a quota answers `None` through the gateway, read afresh by default."""
  exchange = await sdk.exchange('mock:perp')

  assert await exchange.volume_quota() is None
  assert mock_state.ttls == [('volume_quota', None)]


@pytest.mark.asyncio
async def test_a_request_the_gateway_cannot_read_raises_value_error(
  sdk: ProxySDK, monkeypatch: pytest.MonkeyPatch
) -> None:
  """An older gateway refuses a call or stream it does not know, at once."""
  market = await sdk.perp_market(MARKET_ID)
  exchange = await sdk.exchange('mock:perp')

  def old_decoder(data: str | bytes) -> codec.ClientMsg:
    """Decode like a gateway that predates every request."""
    raise msgspec.ValidationError("Invalid value 'volume_quota' - at `$.tag`")

  monkeypatch.setattr(codec, 'decode_client', old_decoder)
  with pytest.raises(ValueError, match='cannot read this request'):
    await exchange.volume_quota()
  with pytest.raises(ValueError, match='cannot read this request'):
    async with market.depth_stream() as stream:
      async for _ in stream:
        pass


@pytest.mark.asyncio
async def test_volume_quota_errors_survive_gateway(
  sdk: ProxySDK, mock_state: MockState, monkeypatch: pytest.MonkeyPatch
) -> None:
  """A failed venue read raises its SDK error through the gateway; it never reads as `None`."""

  async def fail(self: MockExchange, *, ttl: timedelta | None = None) -> VolumeQuota:
    """Fail like a rejected credential."""
    raise AuthError('token rejected')

  monkeypatch.setattr(MockExchange, 'volume_quota', fail)
  exchange = await sdk.exchange('mock:perp')

  with pytest.raises(AuthError, match='token rejected'):
    await exchange.volume_quota()


@pytest.mark.asyncio
async def test_a_margin_snapshot_crosses_the_gateway_in_one_request(
  sdk: ProxySDK, mock_state: MockState, monkeypatch: pytest.MonkeyPatch
) -> None:
  """The gateway reads every part under the caller's `ttl`; the methods run here."""
  monkeypatch.setattr(MockMarket, 'COMPOSES_MARGIN', True)
  market = await sdk.perp_market(MARKET_ID)
  sent: list[str] = []
  call = sdk._conn.call

  async def record(req: codec.CallReq, **kwargs: timedelta) -> Any:
    """Keep the kind of each request."""
    sent.append(codec.tag(req))
    return await call(req, **kwargs)

  monkeypatch.setattr(sdk._conn, 'call', record)
  ttl = timedelta(seconds=1)
  margin = await market.margin(ttl=ttl)
  assert margin == LeveragedMargin(
    as_of=margin.as_of,
    funding=Funds(
      collateral_id='mock:perp', equity=Decimal(100), free_collateral=Decimal(80)
    ),
    rate=Decimal(1),
    leverage=Decimal(5),
    counted_position=Decimal(0),
    limits=RemainingPositionLimit(long=Decimal(250)),
    mark=Decimal(50),
    turns_around=False,
    maintenance_ratio=Decimal('0.1'),
  )
  assert {t for _, t in mock_state.ttls} == {ttl}
  assert margin.available_qty('buy', Decimal(50), Decimal(0)) == 5
  assert margin.hold(Decimal(5), Decimal(50), Decimal(0)) == Hold(
    collateral_id='mock:perp', amount=Decimal(50)
  )
  assert sent == ['margin']


@pytest.mark.asyncio
async def test_a_market_without_margin_snapshots_says_so_through_the_gateway(
  sdk: ProxySDK,
) -> None:
  """As it does without one."""
  market = await sdk.perp_market(MARKET_ID)
  with pytest.raises(NotSupported, match='Margin snapshots are not supported'):
    await market.margin()


@pytest.mark.asyncio
async def test_remaining_position_limit_through_gateway(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """The remaining position limit crosses the gateway with its unknown direction kept as `None`."""
  market = await sdk.perp_market(MARKET_ID)
  ttl = timedelta(seconds=1)

  assert await market.remaining_position_limit(ttl=ttl) == RemainingPositionLimit(
    long=Decimal('250'), short=None
  )
  assert mock_state.ttls[-1] == ('remaining_position_limit', ttl)


@pytest.mark.asyncio
async def test_perp_position_keeps_the_liquidation_price_through_gateway(
  sdk: ProxySDK,
) -> None:
  """A proxied market's `perp_position()` carries the venue's liquidation price, read
  as `agentctl` reads it: `(await sdk.market(id)).perp_position()`."""
  market = await sdk.market(MARKET_ID)
  assert isinstance(market, PerpMarket)
  assert await market.perp_position() == PerpPosition(
    size=Decimal('-3'), entry_price=Decimal('0.31'), liquidation_price=Decimal('0.4')
  )


@pytest.mark.asyncio
async def test_ambiguous_api_error_is_not_order_rejected_through_gateway(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  mock_state.place_order_error = ApiError(502, 'Bad Gateway')
  market = await sdk.perp_market(MARKET_ID)
  order: Order = {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('100')}

  with pytest.raises(ApiError) as raised:
    await market.place_order(order)

  assert not isinstance(raised.value, OrderRejected)


@pytest.mark.asyncio
async def test_place_order_keeps_filled_qty_through_gateway(sdk: ProxySDK) -> None:
  """The normalized fill crosses the gateway as a `Decimal`."""
  market = await sdk.perp_market(MARKET_ID)
  order: Order = {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('100')}

  response = await market.place_order(order)

  assert response.id == 'order-1'
  assert response.filled_qty == Decimal('0.5')


@pytest.mark.parametrize('filled_qty', [Decimal('0.123456789'), None])
def test_place_order_response_roundtrips(filled_qty: Decimal | None) -> None:
  """`filled_qty`, known or not, survives the server codec."""
  msg = codec.PlaceOrderResp(
    id='p', response=OrderResponse(id='o', filled_qty=filled_qty)
  )
  assert codec.decode_server(codec.encode_server(msg)) == msg


@pytest.mark.asyncio
async def test_confirm_crosses_the_gateway(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """`confirm` reaches the gateway's market, which answers the final fill."""
  mock_state.order_state = OrderState(
    id='order-1',
    price=Decimal('100'),
    qty=Decimal('1'),
    filled_qty=Decimal('0.75'),
    active=False,
  )
  market = await sdk.perp_market(MARKET_ID)
  order: Order = {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('100')}

  response = await market.place_order(order, confirm=timedelta(seconds=2))

  assert response == OrderResponse(id='order-1', filled_qty=Decimal('0.75'))
  assert mock_state.confirms == [timedelta(seconds=2)]


@pytest.mark.asyncio
@pytest.mark.parametrize('seconds', [-1, 61])
async def test_gateway_refuses_out_of_range_confirm_before_placing(
  sdk: ProxySDK, mock_state: MockState, seconds: float
) -> None:
  """A negative or over-long `confirm` is refused; nothing is placed."""
  market = await sdk.perp_market(MARKET_ID)
  order: Order = {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('100')}

  with pytest.raises(ValueError):
    await market.place_order(order, confirm=timedelta(seconds=seconds))

  assert mock_state.confirms == []


def test_unconfirmed_place_order_frames_are_unchanged() -> None:
  """Without `confirm`, the request frame has no `confirm` key."""
  order: Order = {'type': 'LIMIT', 'qty': Decimal('1'), 'price': Decimal('100')}
  req = codec.PlaceOrderReq(id='p', market_id=MARKET_ID, order=order)
  confirmed = codec.PlaceOrderReq(id='p', market_id=MARKET_ID, order=order, confirm=2.5)

  assert set(json.loads(codec.encode_client(req))) == {
    'tag',
    'id',
    'market_id',
    'order',
    'settings',
  }
  assert json.loads(codec.encode_client(confirmed))['confirm'] == 2.5
  assert codec.decode_client(codec.encode_client(confirmed)) == confirmed


@pytest.mark.asyncio
async def test_replace_order_through_gateway(sdk: ProxySDK) -> None:
  """A single replace crosses the gateway and returns the order now resting."""
  market = await sdk.perp_market(MARKET_ID)
  order: Order = {'type': 'LIMIT', 'qty': Decimal('1'), 'price': Decimal('100')}

  response = await market.replace_order('old', order)

  assert response.id == 'order-1'


@pytest.mark.asyncio
async def test_place_orders_keeps_per_order_errors_through_gateway(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """A refused order comes back as its error; the others still report their response."""
  mock_state.place_errors = {Decimal('99'): OrderRejected('would cross')}
  market = await sdk.perp_market(MARKET_ID)
  buy: Order = {'type': 'POST_ONLY', 'qty': Decimal('1'), 'price': Decimal('99')}
  sell: Order = {'type': 'POST_ONLY', 'qty': Decimal('-1'), 'price': Decimal('101')}

  results = await market.place_orders([buy, sell])

  assert [type(r) for r in results] == [OrderRejected, OrderResponse]


@pytest.mark.asyncio
async def test_replace_orders_keeps_per_entry_errors_through_gateway(
  sdk: ProxySDK, mock_state: MockState
) -> None:
  """Each entry comes back as its response or its error, as the SDK exception class."""
  mock_state.cancel_errors = {
    'gone': OrderNotFound('gone'),
    'unknown': ApiError('timeout'),
  }
  market = await sdk.perp_market(MARKET_ID)
  order: Order = {'type': 'LIMIT', 'qty': Decimal('1'), 'price': Decimal('100')}

  results = await market.replace_orders(
    [('live', order), ('gone', order), ('unknown', order)]
  )

  assert [type(r) for r in results] == [OrderResponse, OrderResponse, ApiError]
  assert str(results[2]) == 'ApiError(timeout)'


def test_error_messages_share_exception_field_shape() -> None:
  encoded_err = codec.encode_server(
    codec.ErrMsg(id='call-1', error='boom', exc='ApiError')
  )
  encoded_end = codec.encode_server(
    codec.EndMsg(id='stream-1', error='boom', exc='NetworkError')
  )

  err = codec.decode_server(encoded_err)
  end = codec.decode_server(encoded_end)

  assert isinstance(err, codec.ErrMsg)
  assert isinstance(end, codec.EndMsg)
  assert err.exc == 'ApiError'
  assert end.exc == 'NetworkError'


@pytest.mark.asyncio
async def test_cancelled_gateway_stream_does_not_send_end() -> None:
  market = WaitingMarket(MockState())
  gateway = WaitingGateway(MockSDK(MockState()), market=market)  # type: ignore[arg-type]
  ws = FakeWebSocket()
  req = codec.DepthStreamReq(id='stream-1', market_id=MARKET_ID)
  sub_tasks: dict[str, asyncio.Task[None]] = {}

  task = asyncio.create_task(gateway._stream(ws, req, sub_tasks))  # pyright: ignore[reportArgumentType]
  sub_tasks[req.id] = task
  await asyncio.wait_for(market.started.wait(), timeout=1)
  task.cancel()
  await task

  assert ws.sent == []
  assert sub_tasks == {}


@pytest.mark.asyncio
async def test_sdk2_account_fees_and_funding_interval(sdk: ProxySDK):
  """Preserve side-specific rates and the next settlement interval over RPC."""
  fees = await sdk.fees(MARKET_ID)
  assert fees.maker_buy == Decimal('0.001')
  assert fees.taker_sell == Decimal('0.004')
  funding = await sdk.next_funding(MARKET_ID)
  assert funding.interval == timedelta(hours=1)
  assert funding.annualized == Decimal('8.760')
  assert await sdk.funding_rates(MARKET_ID) == []
  assert (await sdk.collateral('mock:perp')).maintenance_ratio == Decimal('0.1')


@pytest.mark.asyncio
async def test_leverage_forwards_ttl_through_gateway(sdk: ProxySDK) -> None:
  """The gateway-side market keeps the shared answers; `ttl` crosses the wire."""
  sent = record_calls(sdk)
  assert await sdk.leverage(MARKET_ID) == Decimal('4')
  assert await sdk.leverage(MARKET_ID, ttl=timedelta(seconds=30)) == Decimal('5')
  requests = [req for req in sent if isinstance(req, codec.LeverageReq)]
  assert [req.ttl for req in requests] == [None, timedelta(seconds=30)]
  assert all(req.market_id == MARKET_ID for req in requests)


@pytest.mark.asyncio
async def test_set_leverage_crosses_the_gateway(
  mock_state: MockState, sdk: ProxySDK
) -> None:
  """`set_leverage` reaches the gateway-side market with its exact value."""
  market = await sdk.perp_market(MARKET_ID)
  await market.set_leverage(Decimal('5'))
  assert mock_state.leverage_set == [Decimal('5')]


@pytest.mark.asyncio
async def test_leverage_not_set_keeps_its_type(
  mock_state: MockState, sdk: ProxySDK
) -> None:
  """A gateway-side `LeverageNotSet` reaches the client as `LeverageNotSet`."""
  mock_state.leverage_error = LeverageNotSet('No cross leverage set for BTC-USD')
  with pytest.raises(LeverageNotSet, match='No cross leverage set'):
    await (await sdk.perp_market(MARKET_ID)).leverage()


@pytest.mark.asyncio
async def test_delta_and_hold_compose_proxied_reads(
  mock_state: MockState, sdk: ProxySDK
) -> None:
  """The defaults need no RPC of their own: position, leverage and collateral ID
  cross the wire, with the caller's `ttl`."""
  market = await sdk.perp_market(MARKET_ID)
  ttl = timedelta(seconds=30)
  assert await market.delta(ttl=ttl) == Decimal(0)
  assert await market.hold(qty=Decimal(2), price=Decimal(100), ttl=ttl) == Hold(
    collateral_id='mock:perp', amount=Decimal(40)
  )
  assert mock_state.ttls == [('position', ttl), ('position', ttl), ('leverage', ttl)]


@pytest.mark.asyncio
async def test_unnarrowed_proxy_market_answers_delta_and_hold(
  mock_state: MockState, sdk: ProxySDK
) -> None:
  """`sdk.market` returns a plain `Market`; delta and hold need no narrowing, and only
  the composed reads cross the wire."""
  sent = record_calls(sdk)
  market: Market = await sdk.market(MARKET_ID)
  assert await market.delta() == Decimal(0)
  assert await market.hold(qty=Decimal(-1), price=Decimal(100)) == Hold(
    collateral_id='mock:perp', amount=Decimal(25)
  )
  assert mock_state.ttls == [('position', None), ('position', None), ('leverage', None)]
  assert {type(req) for req in sent} <= {
    codec.ExchangeReq,
    codec.PositionReq,
    codec.LeverageReq,
    codec.CollateralIdReq,
  }


@pytest.mark.asyncio
async def test_account_and_snapshot_reads_forward_ttl_through_gateway(
  mock_state: MockState, sdk: ProxySDK
) -> None:
  """Every read taking `ttl` hands the caller's value to the gateway-side SDK."""
  ttl = timedelta(milliseconds=1500)
  await sdk.position(MARKET_ID, ttl=ttl)
  await sdk.perp_position(MARKET_ID, ttl=ttl)
  await sdk.perp_collateral(MARKET_ID, ttl=ttl)
  await sdk.perp_collateral('mock:perp', ttl=ttl)
  await sdk.collateral('mock:perp', ttl=ttl)
  await sdk.available_notional(MARKET_ID, ttl=ttl)
  await sdk.next_funding(MARKET_ID, ttl=ttl)
  await sdk.tickers('mock:perp', ttl=ttl)
  await sdk.perp_stats('mock:perp', ttl=ttl)
  await sdk.position(MARKET_ID)
  assert mock_state.ttls == [
    ('position', ttl),
    ('perp_position', ttl),
    ('perp_collateral', ttl),
    ('perp_collateral', ttl),
    ('perp_collateral', ttl),
    ('available_notional', ttl),
    ('next_funding', ttl),
    ('tickers', ttl),
    ('perp_stats', ttl),
    ('position', None),
  ]


@pytest.mark.parametrize(
  'msg',
  [
    codec.LeverageReq(id='l', market_id=MARKET_ID),
    codec.LeverageReq(id='l', market_id=MARKET_ID, ttl=timedelta(0)),
    codec.LeverageReq(id='l', market_id=MARKET_ID, ttl=timedelta(seconds=1.5)),
  ],
)
def test_leverage_request_roundtrips(msg: codec.LeverageReq) -> None:
  """The leverage request keeps its market and `ttl` on the wire, zero included."""
  assert codec.decode_client(codec.encode_client(msg)) == msg


def test_ttl_crosses_the_wire_as_an_iso_duration() -> None:
  """`ttl` is an ISO 8601 duration; a frame without it decodes as a fresh read."""
  msg = codec.PositionReq(id='p', market_id=MARKET_ID, ttl=timedelta(seconds=1))
  assert b'"ttl":"PT1S"' in codec.encode_client(msg)
  frame = b'{"tag":"position","id":"p","market_id":"mock:perp:BTC-USD"}'
  assert codec.decode_client(frame) == codec.PositionReq(id='p', market_id=MARKET_ID)


def test_leverage_response_keeps_decimal_value() -> None:
  """Fractional leverage (dYdX's `1 / effective IMF`) survives as a `Decimal`."""
  msg = codec.LeverageResp(id='l', value=Decimal('1.818181818181818181818181818'))
  assert codec.decode_server(codec.encode_server(msg)) == msg


def record_calls(sdk: ProxySDK) -> list[codec.CallReq]:
  """Record every unary request the proxy sends, still forwarding it."""
  sent: list[codec.CallReq] = []
  call = sdk._conn.call

  async def recording(req: codec.CallReq) -> Any:
    """Record, then forward the request."""
    sent.append(req)
    return await call(req)

  sdk._conn.call = recording  # type: ignore[method-assign]
  return sent


@pytest.mark.asyncio
async def test_market_reports_venue_and_keeps_address(sdk: ProxySDK) -> None:
  """An aliased account reports the gateway's venue; requests keep the account address."""
  sent = record_calls(sdk)
  market = await sdk.perp_market(ALIAS_MARKET_ID)

  assert market.venue_id == VENUE
  assert market.account_id == ALIAS
  assert market.id == ALIAS_MARKET_ID
  assert (market.exchange_id, market.market_id) == ('perp', 'BTC-USD')
  assert (await market.depth()).best_bid.price == Decimal('99')
  assert [type(req) for req in sent] == [codec.ExchangeReq, codec.DepthReq]
  depth = sent[1]
  assert isinstance(depth, codec.DepthReq)
  assert depth.market_id == ALIAS_MARKET_ID


@pytest.mark.asyncio
async def test_resolutions_are_cached_per_address(sdk: ProxySDK) -> None:
  """Repeated market, exchange and venue resolutions do not round-trip again."""
  sent = record_calls(sdk)
  await sdk.perp_market(ALIAS_MARKET_ID)
  spot_view = await sdk.market(ALIAS_MARKET_ID)
  exchange = await sdk.perp_exchange(f'{ALIAS}:perp')
  venue = await sdk.venue(ALIAS)

  assert (exchange.id, exchange.account_id, exchange.venue_id) == (
    f'{ALIAS}:perp',
    ALIAS,
    VENUE,
  )
  assert (venue.id, venue.account_id, venue.venue_id) == (ALIAS, ALIAS, VENUE)
  assert (spot_view.id, spot_view.account_id, spot_view.venue_id) == (
    ALIAS_MARKET_ID,
    ALIAS,
    VENUE,
  )
  assert await sdk.venue(ALIAS) is venue
  assert await venue.exchange('perp') is exchange
  assert [type(req) for req in sent] == [codec.ExchangeReq, codec.VenueReq]


@pytest.mark.asyncio
async def test_unknown_account_fails_resolution_without_caching(sdk: ProxySDK) -> None:
  """Resolution errors surface as before and leave nothing cached."""
  for _ in range(2):
    with pytest.raises(ValueError, match='No account found for venue id: nope'):
      await sdk.market('nope:perp:BTC-USD')
    with pytest.raises(ValueError, match='No account found for venue id: nope'):
      await sdk.venue('nope')
  assert sdk._exchanges == {}
  assert sdk._venues == {}


@pytest.mark.parametrize(
  'msg',
  [
    codec.ExchangeResp(id='e', type='perp', venue_id='hyperliquid'),
    codec.ExchangeResp(id='e', type='spot', venue_id='dydx_testnet'),
    codec.ExchangeResp(id='e', type='margin', venue_id='bitget'),
    codec.VenueResp(id='v', venue_id='hyperliquid'),
  ],
)
def test_resolution_replies_roundtrip(
  msg: codec.ExchangeResp | codec.VenueResp,
) -> None:
  """Resolution replies carry the venue through the codec."""
  assert codec.decode_server(codec.encode_server(msg)) == msg


@pytest.mark.parametrize(
  'raw',
  [
    '{"tag": "exchange", "id": "e", "type": "perp"}',
    '{"tag": "exchange", "id": "e", "type": "perp", "venue_id": "hl"}',
    '{"tag": "venue", "id": "v", "venue_id": "mock"}',
  ],
)
def test_resolution_replies_require_a_known_venue(raw: str) -> None:
  """A reply without a venue, or naming an account key instead, is rejected."""
  with pytest.raises(msgspec.ValidationError):
    codec.decode_server(raw)


@pytest.mark.parametrize(
  'msg',
  [
    codec.VenueReq(id='r', account_id=ALIAS),
    codec.ExchangeReq(id='r', account_id=ALIAS, exchange_id='perp'),
    codec.ExchangesReq(id='r', account_id=ALIAS),
    codec.MarketsReq(id='r', account_id=ALIAS, exchange_id='perp'),
    codec.TickersReq(id='r', account_id=ALIAS, exchange_id='perp'),
    codec.PerpStatsReq(id='r', account_id=ALIAS, exchange_id='perp'),
    codec.ExchangeCollateralReq(id='r', account_id=ALIAS, exchange_id='perp'),
    codec.ExchangePerpCollateralReq(id='r', account_id=ALIAS, exchange_id='perp'),
  ],
)
def test_account_requests_roundtrip(msg: codec.CallReq) -> None:
  """Venue and exchange requests address the venue by `account_id` on the wire."""
  assert codec.decode_client(codec.encode_client(msg)) == msg
  wire = json.loads(codec.encode_client(msg))
  assert wire['account_id'] == ALIAS
  assert 'venue_id' not in wire
