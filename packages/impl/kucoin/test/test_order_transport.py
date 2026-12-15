"""Order entry over KuCoin's trade WebSocket, with REST fallback, against fake connections.

The fake connections stand in for typed-kucoin's `TradeSocketClient`: `alive` and `open`
decide whether a call may go over the socket, and the fake `streams.uta_trade` and
`streams.trade_ws` ops answer with reply frames shaped like the docs' examples (`data`
plus the gateway's `inTime`/`outTime`). Nothing here connects anywhere.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock, Mock

import pytest
import websockets
from typing_extensions import Any, cast
from typed_core.exceptions import (
  AuthError as TypedAuthError,
  BadRequest as TypedBadRequest,
  NetworkError as TypedNetworkError,
)
from typed_kucoin import KuCoin
from typed_kucoin.core.transport.trade_ws import TradeSocketClient
from typed_kucoin.schemas import FuturesContract, SpotSymbol

from tribulnation.kucoin import KucoinMarket
from tribulnation.kucoin.market import transport
from tribulnation.kucoin.market.common import Mode, Shared
from tribulnation.kucoin.market.perp import LinearPerpMarket
from tribulnation.kucoin.market.spot import SpotMarket
from tribulnation.kucoin.market.transport import Line, OrderTransport, alive
from tribulnation.kucoin.market.uta import UtaPerpMarket
from tribulnation.sdk.core import NetworkError, OrderNotFound, OrderRejected
from tribulnation.sdk.market import Order

D = Decimal
NOW = datetime.now(timezone.utc).replace(microsecond=0)
IN = NOW + timedelta(microseconds=10)
OUT = NOW + timedelta(microseconds=250)
MULTIPLIER = D('0.001')
Row = dict[str, Any]
"""A fake venue row."""
POST_ONLY: Order = {
  'type': 'POST_ONLY',
  'qty': D('0.003'),
  'price': D('64750'),
  'client_order_id': 'mine',
}


class FakeFuture:
  """A settled `ctx_future` whose connection is up or down."""

  def __init__(self, conn: 'FakeConn'):
    transport = SimpleNamespace(abort=conn.abort)
    self.ctx = SimpleNamespace(alive=conn.up, ws=SimpleNamespace(transport=transport))

  def done(self) -> bool:
    """Always settled."""
    return True

  def cancelled(self) -> bool:
    """Never cancelled."""
    return False

  def exception(self) -> None:
    """Never failed."""

  def result(self) -> SimpleNamespace:
    """The connection context."""
    return self.ctx


class FakeConn:
  """A `TradeSocketClient` that is logged in or not, and can fail to open."""

  def __init__(self, *, up: bool = True, fail: Exception | None = None):
    self.up = up
    self.fail = fail
    self.opens = 0
    self.abort = Mock()
    self.close = AsyncMock(side_effect=self.closed)

  async def closed(self, ctx: object):
    """Closing the socket takes the connection down."""
    self.up = False

  @property
  def conn(self) -> 'FakeConn':
    """The socket is the client itself here."""
    return self

  @property
  def ctx_future(self) -> FakeFuture:
    """The current connection."""
    return FakeFuture(self)

  async def open(self):
    """Log in, or fail before anything is sent."""
    self.opens += 1
    if self.fail is not None:
      raise self.fail
    self.up = True


def frame(data: Row) -> Row:
  """A successful reply frame around `data`."""
  return {'code': '200000', 'id': '1', 'data': data, 'inTime': IN, 'outTime': OUT}


def refused(code: str, msg: str = 'refused') -> TypedBadRequest:
  """A KuCoin error code, as typed-kucoin raises it from REST and from reply frames."""
  return TypedBadRequest(code, msg, {'code': code, 'msg': msg})


def spot_symbol() -> SpotSymbol:
  """BTC-USDT constraints as `/api/v2/symbols` sends them."""
  return cast(
    SpotSymbol,
    dict(
      symbol='BTC-USDT',
      baseCurrency='BTC',
      quoteCurrency='USDT',
      feeCurrency='USDT',
      enableTrading=True,
      priceIncrement=D('0.1'),
      baseIncrement=D('0.00001'),
      baseMinSize=D('0.00001'),
      baseMaxSize=D('10000'),
      minFunds=D('0.1'),
    ),
  )


def contract() -> FuturesContract:
  """XBTUSDTM, 0.001 BTC per lot."""
  return cast(
    FuturesContract,
    dict(
      symbol='XBTUSDTM',
      expireDate=None,
      isInverse=False,
      quoteCurrency='USDT',
      settleCurrency='USDT',
      multiplier=0.001,
      status='Open',
      lotSize=1,
      tickSize=0.1,
      maxOrderQty=1000000,
    ),
  )


def uta_order(**fields: Any) -> Row:
  """A UTA order as Get Order Details sends it."""
  row: Row = {
    'tradeType': 'FUTURES',
    'orderId': 'o1',
    'clientOid': 'mine',
    'symbol': 'XBTUSDTM',
    'side': 'BUY',
    'orderType': 'LIMIT',
    'size': D(3),
    'sizeUnit': 'UNIT',
    'price': D('64750'),
    'filledSize': D(0),
    'avgPrice': D(0),
    'fee': D(0),
    'feeCurrency': 'USDT',
    'status': 2,
    'timeInForce': 'GTC',
    'postOnly': True,
    'reduceOnly': False,
    'stp': '',
    'orderTime': NOW,
    'updatedTime': NOW,
  }
  return row | fields


class Fake:
  """One fake client: REST and WebSocket ops, and the two order-entry connections."""

  def __init__(
    self,
    *,
    transport: OrderTransport = 'ws',
    mode: Mode = 'unified',
    uta: FakeConn | None = None,
    classic: FakeConn | None = None,
  ):
    self.uta_conn = uta if uta is not None else FakeConn()
    self.classic_conn = classic if classic is not None else FakeConn()
    ack: Row = {'tradeType': 'FUTURES', 'orderId': 'o1', 'clientOid': 'mine', 'ts': NOW}
    self.rest = SimpleNamespace(
      place=AsyncMock(return_value=ack),
      cancel=AsyncMock(return_value={'tradeType': 'FUTURES', 'orderId': 'o1'}),
      detail=AsyncMock(return_value=uta_order()),
    )
    self.ws = SimpleNamespace(
      order=AsyncMock(return_value=frame(ack)),
      cancel=AsyncMock(return_value=frame({'tradeType': 'FUTURES', 'orderId': 'o1'})),
    )
    self.futures = SimpleNamespace(
      add=AsyncMock(return_value={'orderId': 'f1', 'clientOid': 'mine'}),
      cancel_by_order_id=AsyncMock(return_value={'cancelledOrderIds': ['f1']}),
      get_by_client_oid=AsyncMock(return_value=None),
    )
    self.spot = SimpleNamespace(
      add_sync=AsyncMock(),
      cancel_by_order_id_sync=AsyncMock(return_value={'orderId': 's1'}),
    )
    self.trade_ws = SimpleNamespace(
      futures_order=AsyncMock(
        return_value=frame({'orderId': 'f1', 'clientOid': 'mine'})
      ),
      futures_cancel=AsyncMock(return_value=frame({'cancelledOrderIds': ['f1']})),
      spot_sync_order=AsyncMock(),
      spot_sync_cancel=AsyncMock(return_value=frame({'orderId': 's1'})),
    )
    client = SimpleNamespace(
      default_client=SimpleNamespace(credentials='creds'),
      uta=SimpleNamespace(orders=self.rest),
      futures=SimpleNamespace(orders=self.futures),
      spot=SimpleNamespace(orders_hf=self.spot),
      streams=SimpleNamespace(uta_trade=self.ws, trade_ws=self.trade_ws),
      uta_trade_ws_client=self.uta_conn,
      trade_ws_client=self.classic_conn,
    )
    self.shared = Shared(
      client=cast(KuCoin, client),
      spot={'BTC-USDT': spot_symbol()},
      perp={'XBTUSDTM': contract()},
      account_id='kc',
      mode=mode,
      order_transport=transport,
      leverages={'XBTUSDTM': 5},
    )

  def uta_perp(self) -> UtaPerpMarket:
    """The UTA perpetual."""
    return UtaPerpMarket(
      shared=self.shared, symbol='XBTUSDTM', contract_multiplier=MULTIPLIER
    )

  def classic_perp(self) -> LinearPerpMarket:
    """The Classic perpetual."""
    return LinearPerpMarket(
      shared=self.shared, symbol='XBTUSDTM', contract_multiplier=MULTIPLIER
    )

  def classic_spot(self) -> SpotMarket:
    """The Classic spot pair."""
    return SpotMarket(shared=self.shared, symbol='BTC-USDT')


async def settle(fake: Fake, line: Line):
  """Let the background connect of `line` finish."""
  if (task := fake.shared.sockets.opening.get(line)) is not None:
    await task


# --- choosing the transport ----------------------------------------------------------


def test_ws_is_the_default_and_the_environment_can_choose(
  monkeypatch: pytest.MonkeyPatch,
):
  """Unset, orders go over the trade WebSocket; `KUCOIN_ORDER_TRANSPORT` or the argument
  choose REST, the argument first."""
  monkeypatch.delenv(transport.TRANSPORT_ENV, raising=False)
  assert KucoinMarket.new('k', 's', 'p').shared.order_transport == 'ws'
  monkeypatch.setenv(transport.TRANSPORT_ENV, 'REST')
  assert KucoinMarket.new('k', 's', 'p').shared.order_transport == 'rest'
  venue = KucoinMarket.new('k', 's', 'p', order_transport='ws')
  assert venue.shared.order_transport == 'ws'
  monkeypatch.delenv(transport.TRANSPORT_ENV)
  venue = KucoinMarket.new('k', 's', 'p', order_transport='rest')
  assert venue.shared.order_transport == 'rest'
  monkeypatch.setenv(transport.TRANSPORT_ENV, 'grpc')
  with pytest.raises(ValueError, match='KUCOIN_ORDER_TRANSPORT'):
    KucoinMarket.new('k', 's', 'p')


async def test_rest_transport_never_touches_the_sockets():
  """With `'rest'`, place and cancel use REST and no connection is opened."""
  fake = Fake(transport='rest')
  market = fake.uta_perp()
  response = await market.place_order(POST_ONLY)
  await market.cancel_order('o1')
  assert response.id == 'o1' and 'inTime' not in response.details
  assert fake.rest.place.await_count == 1 and fake.rest.cancel.await_count == 1
  assert fake.ws.order.await_count == 0 and fake.ws.cancel.await_count == 0
  assert fake.uta_conn.opens == 0 and not fake.shared.sockets.opening


async def test_unopened_typed_connection_is_not_alive():
  """A real typed-kucoin connection that never opened reads as down, without dialling."""
  client = KuCoin.new(api_key='k', api_secret='s', api_passphrase='p')
  assert not alive(client.uta_trade_ws_client)
  assert not alive(client.trade_ws_client)


# --- UTA over the socket -------------------------------------------------------------


async def test_uta_orders_and_cancels_go_over_the_socket_with_gateway_times():
  """A logged-in socket carries the REST request unchanged; answers gain inTime/outTime."""
  fake = Fake()
  market = fake.uta_perp()
  response = await market.place_order(POST_ONLY)
  assert response.id == 'o1' and response.filled_qty is None
  assert response.details['inTime'] == IN and response.details['outTime'] == OUT
  assert response.details['clientOid'] == 'mine'
  request = fake.ws.order.await_args.args[0]
  assert request['clientOid'] == 'mine' and request['size'] == D(3)
  assert request['tradeType'] == 'FUTURES' and request['postOnly'] is True
  ack = await market.cancel_order('o1')
  assert ack['orderId'] == 'o1' and ack['outTime'] == OUT
  assert fake.ws.cancel.await_args.args == ('FUTURES',)
  assert fake.ws.cancel.await_args.kwargs == {'symbol': 'XBTUSDTM', 'order_id': 'o1'}
  assert fake.rest.place.await_count == 0 and fake.rest.cancel.await_count == 0


async def test_socket_down_uses_rest_and_connects_in_the_background():
  """The first order goes over REST while the socket logs in; the next uses it."""
  fake = Fake(uta=FakeConn(up=False))
  market = fake.uta_perp()
  first = await market.place_order(POST_ONLY)
  assert 'inTime' not in first.details and fake.rest.place.await_count == 1
  await settle(fake, 'uta')
  assert fake.uta_conn.opens == 1
  second = await market.place_order(POST_ONLY)
  assert second.details['inTime'] == IN and fake.ws.order.await_count == 1


async def test_reconnects_pause_before_connecting(monkeypatch: pytest.MonkeyPatch):
  """After the first connect, each new one waits `RECONNECT_PAUSE` (KuCoin asks 3-5 s)."""
  pauses: list[float] = []

  async def sleep(seconds: float):
    """Record the pause without waiting."""
    pauses.append(seconds)

  monkeypatch.setattr(transport.asyncio, 'sleep', sleep)
  fake = Fake(uta=FakeConn(up=False, fail=TypedNetworkError('refused')))
  market = fake.uta_perp()
  await market.place_order(POST_ONLY)
  await settle(fake, 'uta')
  await market.place_order(POST_ONLY)
  await settle(fake, 'uta')
  assert pauses == [0.0, transport.RECONNECT_PAUSE]
  assert fake.rest.place.await_count == 2 and fake.ws.order.await_count == 0


async def test_failure_before_sending_falls_back_to_rest():
  """A login that fails as the order is about to go sends it over REST instead."""
  conn = FakeConn(fail=TypedAuthError('400003', 'KC-API-KEY not exists.'))
  fake = Fake(uta=conn)
  response = await fake.uta_perp().place_order(POST_ONLY)
  assert response.id == 'o1' and fake.rest.place.await_count == 1
  assert fake.ws.order.await_count == 0


async def test_refusals_over_the_socket_keep_their_codes():
  """A reply frame's error code maps exactly as REST's does; REST is not tried."""
  fake = Fake()
  fake.ws.order.side_effect = refused('400100', 'post only would take')
  with pytest.raises(OrderRejected):
    await fake.uta_perp().place_order(POST_ONLY)
  fake.ws.cancel.side_effect = refused('116101', 'Order ID not found')
  with pytest.raises(OrderNotFound):
    await fake.uta_perp().cancel_order('o1')
  assert fake.rest.place.await_count == 0 and fake.rest.cancel.await_count == 0
  assert fake.uta_conn.up


# --- no answer after sending ---------------------------------------------------------


async def test_unanswered_order_is_found_by_its_client_id_and_never_resent():
  """A drop after sending looks the order up by clientOid; it is not placed again."""
  fake = Fake()
  fake.ws.order.side_effect = TypedNetworkError('WebSocket connection closed')
  response = await fake.uta_perp().place_order(POST_ONLY)
  assert response.id == 'o1' and response.filled_qty is None
  assert fake.rest.detail.await_args.kwargs == {
    'symbol': 'XBTUSDTM',
    'client_oid': 'mine',
  }
  assert fake.rest.place.await_count == 0 and fake.ws.order.await_count == 1
  assert fake.uta_conn.abort.call_count == 1 and fake.uta_conn.close.await_count == 1
  assert not fake.uta_conn.up


async def test_unanswered_order_not_found_stays_unknown():
  """When the lookup finds nothing the order may still arrive: NetworkError, no resend."""
  fake = Fake()
  fake.ws.order.side_effect = TypedNetworkError('No reply to uta.order within 10s')
  fake.rest.detail.side_effect = refused('116102', 'Client order ID not found')
  with pytest.raises(NetworkError) as error:
    await fake.uta_perp().place_order(POST_ONLY)
  assert isinstance(error.value, transport.Unacknowledged)
  assert not isinstance(error.value, OrderRejected)
  assert fake.rest.place.await_count == 0 and fake.ws.order.await_count == 1


async def test_unanswered_order_found_dead_is_refused():
  """Found already finished with nothing filled (a crossing post-only): refused."""
  fake = Fake()
  fake.ws.order.side_effect = TypedNetworkError('WebSocket connection closed')
  fake.rest.detail.return_value = uta_order(status=5)
  with pytest.raises(OrderRejected):
    await fake.uta_perp().place_order(POST_ONLY)


async def test_unanswered_order_found_filled_reports_the_fill():
  """Found finished with a fill: the response carries the filled base quantity."""
  fake = Fake()
  fake.ws.order.side_effect = TypedNetworkError('WebSocket connection closed')
  fake.rest.detail.return_value = uta_order(status=3, filledSize=D(3))
  response = await fake.uta_perp().place_order(POST_ONLY)
  assert response.filled_qty == D('0.003')


async def test_unanswered_cancel_is_resent_over_rest():
  """Cancelling twice is harmless: a cancel without a reply is sent again over REST."""
  fake = Fake()
  fake.ws.cancel.side_effect = TypedNetworkError('WebSocket connection closed')
  ack = await fake.uta_perp().cancel_order('o1')
  assert ack == {'tradeType': 'FUTURES', 'orderId': 'o1'}
  assert fake.rest.cancel.await_args.kwargs == {'symbol': 'XBTUSDTM', 'order_id': 'o1'}
  assert fake.uta_conn.close.await_count == 1


async def silent(*args: object, **kwargs: object):
  """A socket call whose reply never comes."""
  await asyncio.sleep(3600)


async def test_silent_socket_cancel_goes_to_rest_after_the_deadline(
  monkeypatch: pytest.MonkeyPatch,
):
  """A cancel on a socket that still looks open but never answers is re-sent over REST
  after `CANCEL_DEADLINE`, not typed-kucoin's 10 s reply timeout."""
  monkeypatch.setattr(transport, 'CANCEL_DEADLINE', 0.05)
  fake = Fake()
  fake.ws.cancel.side_effect = silent
  start = time.monotonic()
  ack = await fake.uta_perp().cancel_order('o1')
  assert time.monotonic() - start < 1
  assert ack == {'tradeType': 'FUTURES', 'orderId': 'o1'}
  assert fake.rest.cancel.await_count == 1 and fake.uta_conn.abort.call_count == 1


async def test_silent_socket_order_is_looked_up_after_the_deadline(
  monkeypatch: pytest.MonkeyPatch,
):
  """A placement that gets no reply within `PLACE_DEADLINE` is looked up over REST and
  never re-sent."""
  monkeypatch.setattr(transport, 'PLACE_DEADLINE', 0.05)
  fake = Fake()
  fake.ws.order.side_effect = silent
  start = time.monotonic()
  response = await fake.uta_perp().place_order(POST_ONLY)
  assert time.monotonic() - start < 1
  assert response.id == 'o1' and fake.rest.detail.await_count == 1
  assert fake.rest.place.await_count == 0 and fake.uta_conn.abort.call_count == 1


async def test_resent_cancel_of_a_gone_order_reports_not_found():
  """If the unanswered cancel did land, the REST resend answers that the order is gone."""
  fake = Fake()
  fake.ws.cancel.side_effect = TypedNetworkError('WebSocket connection closed')
  fake.rest.cancel.side_effect = refused('116101', 'Order ID not found')
  with pytest.raises(OrderNotFound):
    await fake.uta_perp().cancel_order('o1')


async def test_concurrent_orders_share_one_socket():
  """Both sides of a quote go over the one connection at once."""
  fake = Fake()
  market = fake.uta_perp()
  bid: Order = {**POST_ONLY, 'client_order_id': 'bid'}
  ask: Order = {**POST_ONLY, 'qty': D('-0.003'), 'client_order_id': 'ask'}
  await asyncio.gather(market.place_order(bid), market.place_order(ask))
  sent = sorted(c.args[0]['clientOid'] for c in fake.ws.order.await_args_list)
  assert sent == ['ask', 'bid'] and fake.rest.place.await_count == 0


# --- Classic over the socket ---------------------------------------------------------


async def test_classic_futures_use_the_classic_socket():
  """Classic perpetuals send `futures.order`/`futures.cancel` with the REST body."""
  fake = Fake(mode='classic')
  market = fake.classic_perp()
  response = await market.place_order(POST_ONLY)
  assert response.id == 'f1' and response.details['inTime'] == IN
  request = fake.trade_ws.futures_order.await_args.args[0]
  assert request['clientOid'] == 'mine' and request['leverage'] == 5
  await market.cancel_order('f1')
  assert fake.trade_ws.futures_cancel.await_args.kwargs == {
    'symbol': 'XBTUSDTM',
    'order_id': 'f1',
  }
  assert fake.futures.add.await_count == 0
  assert fake.futures.cancel_by_order_id.await_count == 0
  assert fake.uta_conn.opens == 0


async def test_classic_futures_unanswered_order_not_found_stays_unknown():
  """A `data: null` lookup by clientOid is "not found": the NetworkError stands."""
  fake = Fake(mode='classic')
  fake.trade_ws.futures_order.side_effect = TypedNetworkError('connection closed')
  with pytest.raises(transport.Unacknowledged):
    await fake.classic_perp().place_order(POST_ONLY)
  assert fake.futures.get_by_client_oid.await_args.args == ('mine',)
  assert fake.futures.add.await_count == 0


async def test_classic_spot_places_and_cancels_synchronously_over_the_socket():
  """Spot sends `spot.sync_order`, so a crossing post-only is still refused at once."""
  fake = Fake(mode='classic')
  market = fake.classic_spot()
  filled: Row = {
    'orderId': 's1',
    'status': 'open',
    'dealSize': D(0),
    'clientOid': 'mine',
  }
  fake.trade_ws.spot_sync_order.return_value = frame(filled)
  order: Order = {**POST_ONLY, 'qty': D('0.001'), 'price': D('100')}
  response = await market.place_order(order)
  assert response.id == 's1' and response.details['outTime'] == OUT
  assert fake.trade_ws.spot_sync_order.await_args.args[0]['clientOid'] == 'mine'
  dead: Row = {'orderId': 's2', 'status': 'done', 'dealSize': D(0)}
  fake.trade_ws.spot_sync_order.return_value = frame(dead)
  with pytest.raises(OrderRejected):
    await market.place_order(order)
  await market.cancel_order('s1')
  assert fake.trade_ws.spot_sync_cancel.await_args.kwargs == {
    'symbol': 'BTC-USDT',
    'order_id': 's1',
  }
  assert fake.spot.add_sync.await_count == 0


# --- lifecycle -----------------------------------------------------------------------


async def test_exit_stops_a_background_connect():
  """Leaving the client cancels a connect still waiting to start."""
  fake = Fake(uta=FakeConn(up=False))
  sockets = fake.shared.sockets
  sockets.attempted.add('uta')
  await fake.uta_perp().place_order(POST_ONLY)
  task = sockets.opening['uta']
  assert not task.done()
  async with sockets.closing():
    pass
  assert task.cancelled() and not sockets.opening and fake.uta_conn.opens == 0


# --- against a real typed-kucoin connection and a local fake host --------------------

WELCOME: Row = {'sessionId': 's', 'data': 'welcome', 'pingInterval': 18000}
UTA_ORDER_REPLY: Row = {
  'code': '200000',
  'op': 'uta.order',
  'data': {'clientOid': 'mine', 'orderId': 'w1', 'tradeType': 'FUTURES'},
  'inTime': 1768896988634568000,
  'outTime': 1768896988636220000,
}
"""The docs' `uta.order` reply, nanosecond gateway times."""


class Host:
  """A fake `wsapi.kucoin.com/v2/private`: welcomes any `op: auth`, answers `uta.order`,
  drops the connection on the next order when `drop` is set, or stops reading (a stalled,
  black-holed peer) when `stall` is set."""

  def __init__(self):
    self.connections = 0
    self.orders: list[Row] = []
    self.drop = False
    self.stall = False
    self.released = asyncio.Event()
    """Set to let a stalled connection end."""

  async def handle(self, ws: Any):
    """Run one connection."""
    self.connections += 1
    auth = json.loads(await ws.recv())
    assert auth['op'] == 'auth' and auth['enable_ns'] == 'true'
    await ws.send(json.dumps(WELCOME))
    async for raw in ws:
      msg = json.loads(raw)
      if msg['op'] == 'uta.order':
        self.orders.append(msg)
        if self.drop:
          self.drop = False
          await ws.close()
          return
        if self.stall:
          self.stall = False
          ws.transport.pause_reading()
          await self.released.wait()
          ws.transport.abort()
          return
        await ws.send(json.dumps({**UTA_ORDER_REPLY, 'id': msg['id']}))


async def test_real_socket_connects_reconciles_a_drop_and_reconnects(
  monkeypatch: pytest.MonkeyPatch,
):
  """REST first, then the socket; a drop after sending is reconciled, never resent, and
  the next connection opens after the pause."""
  monkeypatch.setattr(transport, 'RECONNECT_PAUSE', 0.0)
  host = Host()
  server = await websockets.serve(host.handle, '127.0.0.1', 0)
  port = list(server.sockets)[0].getsockname()[1]
  client = KuCoin.new(api_key='k', api_secret='s', api_passphrase='p')
  client.uta_trade_ws_client = TradeSocketClient.new(
    mode='uta',
    credentials=client.default_client.credentials,
    url=f'ws://127.0.0.1:{port}',
  )
  rest = SimpleNamespace(
    place=AsyncMock(return_value={'tradeType': 'FUTURES', 'orderId': 'r1'}),
    detail=AsyncMock(return_value=uta_order(orderId='w2')),
  )
  vars(client)['uta'] = SimpleNamespace(orders=rest)
  shared = Shared(
    client=client,
    perp={'XBTUSDTM': contract()},
    mode='unified',
    order_transport='ws',
  )
  market = UtaPerpMarket(
    shared=shared, symbol='XBTUSDTM', contract_multiplier=MULTIPLIER
  )
  try:
    async with shared:
      first = await market.place_order(POST_ONLY)
      assert first.id == 'r1' and rest.place.await_count == 1
      await shared.sockets.opening['uta']
      second = await market.place_order(POST_ONLY)
      assert second.id == 'w1' and isinstance(second.details['inTime'], datetime)
      host.drop = True
      third = await market.place_order(POST_ONLY)
      assert third.id == 'w2' and rest.detail.await_count == 1
      assert rest.place.await_count == 1 and len(host.orders) == 2
      fourth = await market.place_order(POST_ONLY)
      assert fourth.id == 'r1' and rest.place.await_count == 2
      await shared.sockets.opening['uta']
      fifth = await market.place_order(POST_ONLY)
      assert fifth.id == 'w1' and host.connections == 2 and len(host.orders) == 3
  finally:
    server.close()
    await server.wait_closed()


async def test_real_stalled_socket_is_aborted_without_a_close_handshake(
  monkeypatch: pytest.MonkeyPatch,
):
  """A peer that stops reading after an order: the deadline passes, the connection is
  aborted at once (a graceful close would wait websockets' 10 s `close_timeout`), and the
  order is looked up over REST."""
  monkeypatch.setattr(transport, 'RECONNECT_PAUSE', 0.0)
  monkeypatch.setattr(transport, 'PLACE_DEADLINE', 0.2)
  host = Host()
  server = await websockets.serve(host.handle, '127.0.0.1', 0)
  port = list(server.sockets)[0].getsockname()[1]
  client = KuCoin.new(api_key='k', api_secret='s', api_passphrase='p')
  client.uta_trade_ws_client = TradeSocketClient.new(
    mode='uta',
    credentials=client.default_client.credentials,
    url=f'ws://127.0.0.1:{port}',
  )
  rest = SimpleNamespace(
    place=AsyncMock(return_value={'tradeType': 'FUTURES', 'orderId': 'r1'}),
    detail=AsyncMock(return_value=uta_order(orderId='w2')),
  )
  vars(client)['uta'] = SimpleNamespace(orders=rest)
  shared = Shared(
    client=client,
    perp={'XBTUSDTM': contract()},
    mode='unified',
    order_transport='ws',
  )
  market = UtaPerpMarket(
    shared=shared, symbol='XBTUSDTM', contract_multiplier=MULTIPLIER
  )
  try:
    async with shared:
      await market.place_order(POST_ONLY)
      await shared.sockets.opening['uta']
      host.stall = True
      start = time.monotonic()
      stalled = await market.place_order(POST_ONLY)
      assert time.monotonic() - start < 2
      assert stalled.id == 'w2' and rest.detail.await_count == 1
      assert len(host.orders) == 1 and rest.place.await_count == 1
      assert not alive(client.uta_trade_ws_client)
  finally:
    host.released.set()
    server.close()
    await server.wait_closed()
