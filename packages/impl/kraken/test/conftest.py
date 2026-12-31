"""Fixtures for Kraken perpetual trading tests: a small in-memory Kraken Futures venue: signed REST over `httpx.MockTransport`
and the WebSocket feeds over a local server.

It matches orders against a fixed book of one perpetual, keeps positions, open
orders and fills, verifies every `Authent` signature, and pushes fills and book
updates on the feeds, so the SDK's order lifecycle can be exercised end to end
without the venue.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import parse_qsl, urlsplit
import asyncio
import base64
import hashlib
import hmac
import itertools
import json
from zlib import crc32
from typing_extensions import Any

import httpx
import pytest_asyncio
import websockets
from websockets.asyncio.server import ServerConnection
from typed_core.http import HttpClient

from tribulnation.kraken.market.impl.futures_state import FuturesState
from tribulnation.kraken.market.impl.mixin import Shared
from tribulnation.kraken.market.perp_market import PerpMarket
from typed_kraken import Kraken
from typed_kraken.core.auth import AuthResult, Credentials, TokenCache
from typed_kraken.core.transport.http import HttpRpcClient
from typed_kraken.core.transport.ws import FuturesConnection, KrakenSocketClient
from typed_kraken.futures_trading.client import KrakenFutures

SECRET = base64.b64encode(b'fake-kraken-futures-secret').decode()
API_KEY = 'fake-key'
SYMBOL = 'PF_POPCATUSD'
NOW = '2026-11-16T10:00:00.000Z'
TOKEN = 'fake-token'


def authent(post_data: str, nonce: str, path: str) -> str:
  """The signature Kraken expects, computed independently of the client."""
  sha = hashlib.sha256((post_data + nonce + path.removeprefix('/derivatives')).encode())
  mac = hmac.new(base64.b64decode(SECRET), sha.digest(), hashlib.sha512)
  return base64.b64encode(mac.digest()).decode()


def num(value: Decimal) -> float:
  """A JSON number, as the venue sends."""
  return float(value)


@dataclass
class Resting:
  """A resting order."""

  id: str
  cli: str | None
  side: str
  kind: str
  price: Decimal
  size: Decimal
  filled: Decimal = Decimal(0)

  def wire(self) -> dict[str, Any]:
    """As events and order status carry it."""
    return {
      'orderId': self.id,
      'cliOrdId': self.cli,
      'type': self.kind,
      'symbol': SYMBOL,
      'side': self.side,
      'quantity': num(self.size + self.filled),
      'filled': num(self.filled),
      'limitPrice': num(self.price),
      'reduceOnly': False,
      'timestamp': NOW,
      'lastUpdateTimestamp': NOW,
    }


@dataclass
class FakeFutures:
  """The venue's state."""

  bid: Decimal = Decimal('0.0276')
  ask: Decimal = Decimal('0.0277')
  depth: Decimal = Decimal('10000')
  """Size available at the best bid and ask."""
  position: Decimal = Decimal(0)
  entry: Decimal = Decimal(0)
  orders: dict[str, Resting] = field(default_factory=dict[str, Resting])
  closed: dict[str, tuple[Resting, str]] = field(
    default_factory=dict[str, tuple[Resting, str]]
  )
  fills: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
  requests: list[tuple[str, str, dict[str, str]]] = field(
    default_factory=list[tuple[str, str, dict[str, str]]]
  )
  sockets: set[ServerConnection] = field(default_factory=set[ServerConnection])
  fill_subscribers: set[ServerConnection] = field(default_factory=set[ServerConnection])
  book_subscribers: set[ServerConnection] = field(default_factory=set[ServerConnection])
  ids: 'itertools.count[int]' = field(default_factory=lambda: itertools.count(1))
  loop: asyncio.AbstractEventLoop | None = None
  pushes: 'list[BookPush]' = field(default_factory=lambda: list(BOOK_PUSHES))
  """The book's snapshot, then its updates."""
  edit_refusal: str | None = None
  """A status `editorder` answers instead of editing, the order left as it was."""

  def transport(self) -> httpx.MockTransport:
    """The REST side."""
    return httpx.MockTransport(self.handle)

  def handle(self, request: httpx.Request) -> httpx.Response:
    """Verify the signature and answer one request."""
    url = urlsplit(str(request.url))
    body = request.content.decode()
    if url.path.endswith('/feeschedules'):
      return self.answer({'feeSchedules': FEE_SCHEDULES})
    signed = body if body else url.query
    assert request.headers['APIKey'] == API_KEY
    assert request.headers['Authent'] == authent(
      signed, request.headers['Nonce'], url.path
    ), 'bad signature'
    params = dict(parse_qsl(url.query))
    endpoint = url.path.rsplit('/v3/', 1)[1]
    self.requests.append((request.method, endpoint, params))
    match endpoint:
      case 'sendorder':
        return self.answer({'sendStatus': self.send(params)})
      case 'editorder':
        return self.answer({'editStatus': self.edit(params)})
      case 'cancelorder':
        return self.answer({'cancelStatus': self.cancel(params['order_id'])})
      case 'batchorder':
        batch = json.loads(dict(parse_qsl(body))['json'])['batchOrder']
        return self.answer({'batchStatus': [self.instruction(i) for i in batch]})
      case 'openorders':
        return self.answer(
          {'openOrders': [self.open_row(o) for o in self.orders.values()]}
        )
      case 'orders/status':
        ids = [v for k, v in parse_qsl(url.query) if k == 'orderIds']
        return self.answer(
          {'orders': [self.status(id) for id in ids if self.known(id)]}
        )
      case 'openpositions':
        return self.answer({'openPositions': self.positions()})
      case 'accounts':
        return self.answer({'accounts': {'flex': FLEX}})
      case 'leveragepreferences':
        return self.answer({'leveragePreferences': []})
      case 'feeschedules/volumes':
        return self.answer({'volumesByFeeSchedule': {FEE_UID: 6_000_000}})
      case 'fills':
        return self.answer({'fills': self.fills[::-1]})
      case _:
        return httpx.Response(404)

  def answer(self, payload: dict[str, Any]) -> httpx.Response:
    """A success envelope."""
    return httpx.Response(200, json={'result': 'success', 'serverTime': NOW, **payload})

  def known(self, id: str) -> bool:
    """Whether an order ID was ever seen."""
    return id in self.orders or id in self.closed

  def status(self, id: str) -> dict[str, Any]:
    """An `orders/status` entry."""
    if id in self.orders:
      order, status = self.orders[id], 'ENTERED_BOOK'
    else:
      order, status = self.closed[id]
    return {'order': {'type': 'ORDER', **order.wire()}, 'status': status}

  def open_row(self, order: Resting) -> dict[str, Any]:
    """An `openorders` row."""
    return {
      'order_id': order.id,
      'cliOrdId': order.cli,
      'status': 'partiallyFilled' if order.filled else 'untouched',
      'side': order.side,
      'orderType': 'lmt',
      'symbol': SYMBOL,
      'limitPrice': num(order.price),
      'filledSize': num(order.filled),
      'unfilledSize': num(order.size),
      'reduceOnly': False,
      'receivedTime': NOW,
      'lastUpdateTime': NOW,
    }

  def positions(self) -> list[dict[str, Any]]:
    """The open position, if any."""
    if self.position == 0:
      return []
    return [
      {
        'side': 'long' if self.position > 0 else 'short',
        'symbol': SYMBOL,
        'price': num(self.entry),
        'fillTime': NOW,
        'size': num(abs(self.position)),
        'unrealizedFunding': 0.0,
      }
    ]

  def crossing(self, side: str, price: Decimal) -> Decimal | None:
    """The price an order at `price` would take at, if it crosses."""
    if side == 'buy' and price >= self.ask:
      return self.ask
    if side == 'sell' and price <= self.bid:
      return self.bid

  def execute(
    self, order: Resting, qty: Decimal, price: Decimal, *, maker: bool
  ) -> dict[str, Any]:
    """Fill `qty` of `order` and push the fill."""
    order.filled += qty
    order.size -= qty
    signed = qty if order.side == 'buy' else -qty
    new = self.position + signed
    if self.position == 0 or (self.position > 0) == (signed > 0):
      self.entry = (self.entry * abs(self.position) + price * qty) / abs(new)
    self.position = new
    fill: dict[str, Any] = {
      'fill_id': f'f{next(self.ids)}',
      'symbol': SYMBOL,
      'side': order.side,
      'order_id': order.id,
      'cliOrdId': order.cli,
      'size': num(qty),
      'price': num(price),
      'fillTime': NOW,
      'fillType': 'maker' if maker else 'taker',
    }
    self.fills.append(fill)
    self.push_fill(fill, fee=qty * price * Decimal('0.0005' if not maker else '0.0002'))
    return {
      'type': 'EXECUTION',
      'executionId': fill['fill_id'],
      'price': num(price),
      'amount': num(qty),
      'orderPriorExecution': order.wire(),
    }

  def send(self, params: dict[str, Any]) -> dict[str, Any]:
    """`sendorder`."""
    kind, side = params['orderType'], params['side']
    order = Resting(
      id=f'o{next(self.ids)}',
      cli=params.get('cliOrdId'),
      side=side,
      kind=kind,
      price=Decimal(params['limitPrice']),
      size=Decimal(params['size']),
    )
    take = self.crossing(side, order.price)
    if kind == 'post' and take is not None:
      return {'status': 'postWouldExecute', 'order_id': order.id, 'orderEvents': []}
    if kind == 'ioc' and take is None:
      return {'status': 'iocWouldNotExecute', 'order_id': order.id, 'orderEvents': []}
    events: list[dict[str, Any]] = []
    if take is not None:
      events.append(self.execute(order, min(order.size, self.depth), take, maker=False))
    if kind == 'ioc' or order.size == 0:
      if order.size > 0:
        events.append({'type': 'CANCEL', 'order': order.wire()})
      self.closed[order.id] = (
        order,
        'FULLY_EXECUTED' if order.size == 0 else 'CANCELLED',
      )
    else:
      self.orders[order.id] = order
      events.append({'type': 'PLACE', 'order': order.wire()})
    return {
      'status': 'placed',
      'order_id': order.id,
      'receivedTime': NOW,
      'orderEvents': events,
    }

  def edit(self, params: dict[str, Any]) -> dict[str, Any]:
    """`editorder`: the open size and price become the new ones."""
    order = self.orders.get(params['orderId'])
    if order is None:
      return {'status': 'orderForEditNotFound', 'orderEvents': []}
    if self.edit_refusal is not None:
      return {'status': self.edit_refusal, 'orderId': order.id, 'orderEvents': []}
    price = Decimal(params['limitPrice'])
    if order.kind == 'post' and self.crossing(order.side, price) is not None:
      del self.orders[order.id]
      self.closed[order.id] = (order, 'CANCELLED')
      return {'status': 'postWouldExecute', 'orderId': order.id, 'orderEvents': []}
    old = order.wire()
    order.price, order.size = price, Decimal(params['size'])
    return {
      'status': 'edited',
      'orderId': order.id,
      'orderEvents': [{'type': 'EDIT', 'old': old, 'new': order.wire()}],
    }

  def cancel(self, id: str) -> dict[str, Any]:
    """`cancelorder`."""
    order = self.orders.pop(id, None)
    if order is None:
      return {'status': 'notFound', 'orderEvents': []}
    self.closed[id] = (order, 'CANCELLED')
    return {
      'status': 'cancelled',
      'order_id': id,
      'orderEvents': [{'type': 'CANCEL', 'order': order.wire()}],
    }

  def instruction(self, instruction: dict[str, Any]) -> dict[str, Any]:
    """One batch instruction."""
    if instruction['order'] == 'send':
      params = {
        k: str(v) for k, v in instruction.items() if k not in ('order', 'order_tag')
      }
      return {**self.send(params), 'order_tag': instruction['order_tag']}
    else:
      return self.cancel(instruction['order_id'])

  def fill_maker(self, id: str, qty: Decimal):
    """Fill a resting order as maker (another trader takes it)."""
    order = self.orders[id]
    self.execute(order, qty, order.price, maker=True)
    if order.size == 0:
      del self.orders[id]
      self.closed[id] = (order, 'FULLY_EXECUTED')

  def push_fill(self, fill: dict[str, Any], *, fee: Decimal):
    """Push a fill on every `executions` subscriber."""
    event = {
      'exec_type': 'trade',
      'order_status': 'partially_filled',
      'exec_id': fill['fill_id'],
      'order_id': fill['order_id'],
      'symbol': SYMBOL,
      'side': fill['side'],
      'last_qty': fill['size'],
      'last_price': fill['price'],
      'liquidity_ind': 'm' if fill['fillType'] == 'maker' else 't',
      'order_type': 'limit',
      'timestamp': datetime.now(timezone.utc).isoformat(),
      'fees': [{'asset': 'USD', 'qty': num(fee)}],
    }
    if fill['cliOrdId'] is not None:
      event['cl_ord_id'] = fill['cliOrdId']
    message = {
      'channel': 'executions',
      'type': 'update',
      'data': [event],
      'sequence': len(self.fills),
    }
    for ws in list(self.fill_subscribers):
      asyncio.ensure_future(ws.send(json.dumps(message)))

  async def serve(self, ws: ServerConnection):
    """The unified WebSocket: `book` and `executions`."""
    self.sockets.add(ws)
    try:
      async for raw in ws:
        msg = json.loads(raw)
        params = msg['params']
        assert params['asset_class'] == 'derivatives'
        reply = {'method': msg['method'], 'req_id': msg['req_id'], 'success': True}
        subscribed = msg['method'] == 'subscribe'
        if params['channel'] == 'executions':
          assert params['token'] == TOKEN
          if subscribed:
            self.fill_subscribers.add(ws)
          await ws.send(json.dumps(reply))
        else:
          symbol = params['symbol'][0]
          if subscribed and ws in self.book_subscribers:
            # Kraken still sends the previous subscription's updates here.
            await ws.send(self.book_push('update', symbol, self.pushes[1]))
          await ws.send(json.dumps(reply))
          if subscribed:
            self.book_subscribers.add(ws)
            await ws.send(self.book_push('snapshot', symbol, self.pushes[0]))
            for push in self.pushes[1:]:
              await ws.send(self.book_push('update', symbol, push))
    finally:
      self.sockets.discard(ws)
      self.fill_subscribers.discard(ws)
      self.book_subscribers.discard(ws)

  def book_push(self, type: str, symbol: str, push: 'BookPush') -> str:
    """One `book` frame. Its numbers are written by hand: the digits matter."""
    bids, asks, best = push

    def rows(levels: list[tuple[str, str]]) -> str:
      """One side."""
      return ','.join(f'{{"price":{p},"qty":{q}}}' for p, q in levels)

    checksum = crc32(best.replace('.', '').encode())
    return (
      f'{{"channel":"book","type":"{type}","data":[{{"symbol":"{symbol}",'
      f'"bids":[{rows(bids)}],"asks":[{rows(asks)}],"checksum":{checksum},'
      '"timestamp":"2026-12-31T10:00:00.000000Z"}]}'
    )


BookPush = tuple[list[tuple[str, str]], list[tuple[str, str]], str]
"""Bids, asks, and the digits Kraken's checksum covers after the push."""

BOOK_PUSHES: list[BookPush] = [
  (
    [('0.02760', '10000'), ('0.02750', '500')],
    [('0.02770', '10000'), ('0.02780', '700')],
    '27701000027807002760100002750500',
  ),
  ([], [('0.02770', '0')], '27807002760100002750500'),
  (
    [('0.02765', '42')],
    [],
    '27807002765422760100002750500',
  ),
]
"""A snapshot; then the best ask leaves, and a bid joins inside the spread."""

FEE_UID = '723888f7-0a8e-4183-8648-f920a22339e3'
FEE_SCHEDULES: list[dict[str, Any]] = [
  {
    'uid': FEE_UID,
    'name': 'MTF Linear Rebate Fees',
    'tiers': [
      {'makerFee': 0.02, 'takerFee': 0.05, 'usdVolume': 0.0},
      {'makerFee': 0.0175, 'takerFee': 0.045, 'usdVolume': 5000000.0},
      {'makerFee': 0.015, 'takerFee': 0.04, 'usdVolume': 10000000.0},
    ],
  }
]
FLEX: dict[str, Any] = {
  'type': 'multiCollateralMarginAccount',
  'currencies': {
    'USD': {
      'quantity': 1000.0,
      'value': 1000.0,
      'collateral': 1000.0,
      'available': 900.0,
    }
  },
  'initialMargin': 10.0,
  'initialMarginWithOrders': 25.0,
  'maintenanceMargin': 5.0,
  'balanceValue': 1000.0,
  'portfolioValue': 1001.0,
  'collateralValue': 1000.0,
  'pnl': 1.0,
  'unrealizedFunding': 0.0,
  'totalUnrealized': 1.0,
  'totalUnrealizedAsMargin': 1.0,
  'availableMargin': 976.0,
  'marginEquity': 1001.0,
}


INSTRUMENT: dict[str, Any] = {
  'symbol': SYMBOL,
  'type': 'flexible_futures',
  'tradeable': True,
  'tradfi': False,
  'platformsPermitted': [],
  'countriesBanned': [],
  'isExpired': False,
  'quote': 'USD',
  'base': 'POPCAT',
  'contractSize': 1,
  'contractValueTradePrecision': 0,
  'tickSize': 0.00001,
  'feeScheduleUid': '723888f7-0a8e-4183-8648-f920a22339e3',
  'retailMarginLevels': [
    {'numNonContractUnits': 0, 'initialMargin': 0.05, 'maintenanceMargin': 0.025}
  ],
  'marginSchedules': {
    'europa': {
      'retail': [
        {'numNonContractUnits': 0, 'initialMargin': 0.1, 'maintenanceMargin': 0.05}
      ]
    }
  },
}


@pytest_asyncio.fixture
async def venue():
  """The fake venue, its WebSocket server running, and a market factory for it."""
  fake = FakeFutures()
  async with websockets.serve(fake.serve, 'localhost', 0) as server:
    fake.loop = asyncio.get_running_loop()
    port = server.sockets[0].getsockname()[1]
    url = f'ws://localhost:{port}'

    def factory(*, schedule: str | None = None, spot_key: bool = True) -> PerpMarket:
      """A market on this venue."""
      return market_on(fake, url, schedule=schedule, spot_key=spot_key)

    yield fake, factory


def client_on(ws_url: str, *, spot_key: bool = True) -> Kraken:
  """A client whose derivatives sockets talk to the fake venue, with a Spot key or not."""

  async def fetch_token() -> AuthResult:
    """What `GetWebSocketsToken` answers."""
    return {'access_token': TOKEN, 'expires_in': 900}

  credentials = Credentials(api_key='spot', private_key=SECRET) if spot_key else None
  return Kraken(
    spot_client=HttpRpcClient(credentials=credentials),
    market_client=KrakenSocketClient.new(ws_url),
    private_client=KrakenSocketClient.new(ws_url),
    futures_market_client=KrakenSocketClient.new(ws_url, connection=FuturesConnection),
    futures_private_client=KrakenSocketClient.new(
      ws_url,
      connection=FuturesConnection,
      token_cache=TokenCache(),
      fetch_token=fetch_token,
    ),
  )


def market_on(
  fake: FakeFutures,
  ws_url: str,
  *,
  schedule: str | None = None,
  spot_key: bool = True,
) -> PerpMarket:
  """A market whose Futures client talks to `fake`."""
  http = HttpClient()
  http._client = httpx.AsyncClient(transport=fake.transport())
  futures = KrakenFutures.new(api_key=API_KEY, private_key=SECRET, http=http)
  shared = Shared(
    client=client_on(ws_url, spot_key=spot_key),
    perp=FuturesState(client=futures, margin_schedule=schedule),
    perp_instruments={SYMBOL: INSTRUMENT},  # type: ignore[dict-item]
    fee_asset='ZUSD',
    account_id='kf',
  )
  return PerpMarket(shared=shared, symbol=SYMBOL)
