"""gTrade on localhost: one HTTP server for the Trading API, the public backends and the
node, and WebSocket servers for the backend's events and the prices. The clients under test are real.
"""

import asyncio
import json
import socket
import threading
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest
import pytest_asyncio
from eth_account.typed_transactions.typed_transaction import TypedTransaction
from eth_utils.crypto import keccak
from hexbytes import HexBytes
from tribulnation.gtrade import GTradeMarket, Report
from tribulnation.gtrade.core import Shared
from tribulnation.gtrade.market import lookup, orders
from tribulnation.gtrade.market.markets import GTradePerpMarket
from tribulnation.sdk.market import Order
from typed_gtrade import GTrade
from websockets.asyncio.server import ServerConnection, serve

from .rows import (
  AGENT_KEY,
  Json,
  MARKET,
  Row,
  TRADER,
  markets,
  order,
  POSITION_ID,
  order_fill,
  position,
  price,
  refusal,
  transaction_of,
  close_call,
  delegated,
)


ACCOUNT = f'/account/{TRADER}'
ETH = 'arbitrum-usdc:ETH/USD'


@dataclass(frozen=True, kw_only=True)
class Call:
  """One HTTP request as the server received it."""

  method: str
  path: str
  """Without the query, and unescaped: `/markets/BTC/USD`."""
  query: Mapping[str, str]
  headers: Mapping[str, str]
  """By lowercase name."""
  body: Row
  """The JSON body, empty without one."""


@dataclass(frozen=True, kw_only=True)
class Reply:
  """One HTTP answer."""

  body: Json
  status: int = 200


def tx_hash(raw: str) -> str:
  """The hash of signed transaction bytes."""
  return '0x' + keccak(hexstr=raw).hex()


@dataclass(kw_only=True)
class Node:
  """An Arbitrum node: it takes each signed transaction once and finds it by hash."""

  calls: list[tuple[str, Sequence[Json]]] = field(
    default_factory=list[tuple[str, Sequence[Json]]]
  )
  """Every JSON-RPC method called, with its parameters."""
  accepted: list[str] = field(default_factory=list[str])
  """The signed bytes it holds, in order."""
  nonce: int = 7
  """The agent's next transaction number."""
  refuse: str | None = None
  """The error to refuse a new transaction with (`nonce too low`, ...)."""
  lose_answers: bool = False
  """Take a transaction, but answer the sender with a 502."""
  down: bool = False
  """Answer every call with a 502, taking nothing."""
  mined: bool = True
  """Whether what it accepted is in a block."""

  @property
  def sent(self) -> list[str]:
    """The bytes of every send, repeats and refused ones included."""
    return [
      str(params[0]) for name, params in self.calls if name.endswith('RawTransaction')
    ]

  def find(self, hash: Json) -> Json:
    """The transaction with this hash, if the node holds it."""
    if hash in [tx_hash(raw) for raw in self.accepted]:
      return {'hash': hash, 'blockNumber': '0x1' if self.mined else None}

  def error(self, message: str) -> Reply:
    """A JSON-RPC error."""
    error: Row = {'code': -32000, 'message': message}
    return Reply(body={'jsonrpc': '2.0', 'id': 1, 'error': error})

  def answer(self, call: Call) -> Reply:
    """Answer one JSON-RPC call."""
    method, params = call.body['method'], call.body['params']
    assert isinstance(method, str) and isinstance(params, list)
    self.calls.append((method, params))
    if self.down:
      return Reply(body=None, status=502)
    elif method == 'eth_getTransactionCount':
      result: Json = hex(self.nonce)
    elif method == 'eth_getTransactionByHash':
      result = self.find(params[0])
    elif method == 'eth_sendRawTransaction':
      raw = str(params[0])
      if raw in self.accepted:
        return self.error('already known')
      elif self.refuse is not None:
        return self.error(self.refuse)
      self.accepted.append(raw)
      self.nonce += 1
      if self.lose_answers:
        return Reply(body=None, status=502)
      result = tx_hash(raw)
    else:
      return self.error(f'the fake node does not serve {method}')
    return Reply(body={'jsonrpc': '2.0', 'id': 1, 'result': result})


@dataclass(kw_only=True)
class Venue:
  """gTrade's HTTP services and an Arbitrum node, on one localhost server.

  It answers what a test sets, and 404 with `NO_ANSWER` anything else. Paths have the
  service's own form: `/markets`, `/account/<address>/positions`, `/orders`, `/info`,
  `/trading-variables/collaterals`, `/api/trading-history/24h`.
  """

  calls: list[Call] = field(default_factory=list[Call])
  """Every request but the node's, in order."""
  node: Node = field(default_factory=Node)
  answers: dict[tuple[str, str], Callable[[Call], Reply]] = field(
    default_factory=dict[tuple[str, str], Callable[[Call], Reply]]
  )
  """How to answer each method and path."""
  url: str = ''
  events_url: str = 'ws://127.0.0.1:1'
  """The WebSocket of the backend's events; the `events` fixture sets it."""
  prices_url: str = 'ws://127.0.0.1:1'
  """The WebSocket of the prices; the `price_feed` fixture sets it."""

  def answer(self, method: str, path: str, body: Json, *, status: int = 200):
    """Answer `method path` with `body` from now on."""
    self.answers[method, path] = lambda _: Reply(body=body, status=status)

  def on(self, method: str, path: str, reply: Callable[[Call], Reply]):
    """Answer `method path` with what `reply` returns for each request."""
    self.answers[method, path] = reply

  def refuse(self, method: str, path: str, code: str, *, status: int = 400):
    """Refuse `method path` from now on, with the venue's `code`."""
    self.answer(method, path, refusal(code), status=status)

  def requests(self, method: str, path: str) -> list[Call]:
    """The requests received for `method path`, in order."""
    return [c for c in self.calls if (c.method, c.path) == (method, path)]

  def reply(self, call: Call) -> Reply:
    """Record and answer one request."""
    if call.path == '/node':
      return self.node.answer(call)
    self.calls.append(call)
    answer = self.answers.get((call.method, call.path))
    if answer is None:
      return Reply(body=refusal('NO_ANSWER'), status=404)
    else:
      return answer(call)

  def shared(
    self,
    *,
    address: str | None = TRADER,
    agent_private_key: str | None = None,
    api_key: str | None = None,
    account_id: str | None = None,
  ) -> Shared:
    """The package's client owner over a real client of this server; public by default,
    with the trader's address."""
    return Shared(
      client=GTrade.new(
        agent=agent_private_key,
        api_key=api_key,
        rpc_url=f'{self.url}/node',
        public=agent_private_key is None and api_key is None,
        urls={
          'trading': self.url,
          'trading_host': self.url,
          'trading_ws': self.prices_url,
          'hyperliquid': self.url,
          'backend': self.url,
          'backend_ws': self.events_url,
          'backend_global': self.url,
          'pricing': self.url,
        },
      ),
      address=address,
      account_id=account_id,
    )

  def public(self) -> GTradeMarket:
    """The venue without credentials nor address."""
    return GTradeMarket(shared=self.shared(address=None))

  def reader(self) -> GTradeMarket:
    """The venue with the trader's API key: it reads the account."""
    return GTradeMarket(shared=self.shared(api_key='gk_test'))

  def trader(self) -> GTradeMarket:
    """The venue with the trader's agent key and the node: it trades."""
    return GTradeMarket(shared=self.shared(agent_private_key=AGENT_KEY))

  def report(self) -> Report:
    """The Report of the trader's address."""
    return Report(shared=self.shared())


def handler_of(venue: Venue) -> type[BaseHTTPRequestHandler]:
  """The request handler that answers for `venue`."""

  class Handler(BaseHTTPRequestHandler):
    """Turn each request into a `Call`, whatever its method."""

    def handle_call(self):
      """Answer one request."""
      url = urlsplit(self.path)
      length = int(self.headers.get('Content-Length') or 0)
      reply = venue.reply(
        Call(
          method=self.command,
          path=unquote(url.path),
          query=dict(parse_qsl(url.query)),
          headers={name.lower(): value for name, value in self.headers.items()},
          body=json.loads(self.rfile.read(length)) if length else {},
        )
      )
      content = json.dumps(reply.body).encode()
      self.send_response(reply.status)
      self.send_header('Content-Type', 'application/json')
      self.send_header('Content-Length', str(len(content)))
      self.end_headers()
      self.wfile.write(content)

    do_GET = do_POST = do_PATCH = do_DELETE = handle_call

    def log_message(self, format: str, *args: object):
      """Stay quiet."""

  return Handler


@dataclass(kw_only=True)
class Events:
  """The backend's event stream: `push` reaches every open connection."""

  connections: set[ServerConnection] = field(default_factory=set[ServerConnection])
  connected: asyncio.Event = field(default_factory=asyncio.Event)
  """Set once a client has connected."""

  async def handler(self, connection: ServerConnection):
    """Hold one connection until its client leaves."""
    self.connections.add(connection)
    self.connected.set()
    await connection.wait_closed()
    self.connections.discard(connection)

  async def push(self, event: Row):
    """Send one event to every connection."""
    await self.connected.wait()
    for connection in list(self.connections):
      await connection.send(json.dumps(event))

  async def drop(self):
    """Close every connection, as a backend that restarts does."""
    for connection in list(self.connections):
      await connection.close(1012)


@dataclass(kw_only=True)
class PriceFeed:
  """The Trading API's `prices` channel."""

  snapshot: list[Json] = field(default_factory=lambda: [price(), price('ETH/USD')])
  """The rows each new subscription gets first, as frame 0."""
  subscriptions: list[ServerConnection] = field(default_factory=list[ServerConnection])
  """The connection of every subscription ever made."""

  async def handler(self, connection: ServerConnection):
    """Answer one connection's requests."""
    async for message in connection:
      request = json.loads(message)
      if request['op'] == 'subscribe':
        assert request['channel'] == 'prices'
        self.subscriptions.append(connection)
        await self.push(0, *self.snapshot, snapshot=True)
        await connection.send(json.dumps({'op': 'subscribed', 'channel': 'prices'}))
      elif request['op'] == 'unsubscribe':
        await connection.send(json.dumps({'op': 'unsubscribed', 'channel': 'prices'}))

  async def push(self, seq: int, *rows: Json, snapshot: bool = False):
    """Send one frame to the last subscription."""
    frame: Row = {
      'channel': 'prices',
      'snapshot': snapshot,
      'seq': seq,
      'data': rows,
    }
    await self.subscriptions[-1].send(json.dumps(frame))


@pytest.fixture(autouse=True)
def localhost_only(monkeypatch: pytest.MonkeyPatch):
  """Refuse every other host, so a URL left out fails instead of reaching the venue."""
  resolve = socket.getaddrinfo

  def local(
    host: str,
    port: int | str | None,
    family: int = 0,
    type: int = 0,
    proto: int = 0,
    flags: int = 0,
  ):
    """`socket.getaddrinfo`, for this machine only."""
    if host not in ('127.0.0.1', 'localhost'):
      raise OSError(f'A test tried to reach {host!r}')
    return resolve(host, port, family, type, proto, flags)

  monkeypatch.setattr(socket, 'getaddrinfo', local)


@pytest.fixture
def venue() -> Iterator[Venue]:
  """A running venue that lists `markets()` and prices BTC/USD and ETH/USD."""
  venue = Venue()
  venue.answer('GET', '/markets', {'data': markets()})
  prices: Sequence[Json] = [price(), price('ETH/USD', mark='2115.8', index='2240.68')]
  venue.answer('GET', '/prices', {'data': prices})
  server = ThreadingHTTPServer(('127.0.0.1', 0), handler_of(venue))
  thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01})
  thread.start()
  venue.url = f'http://127.0.0.1:{server.server_port}'
  yield venue
  server.shutdown()
  server.server_close()
  thread.join()


@pytest_asyncio.fixture
async def events(venue: Venue) -> AsyncIterator[Events]:
  """The running event stream of `venue`; ask for it before building a client."""
  events = Events()
  async with serve(events.handler, '127.0.0.1', 0) as server:
    port = next(iter(server.sockets)).getsockname()[1]
    venue.events_url = f'ws://127.0.0.1:{port}'
    yield events


@pytest_asyncio.fixture
async def price_feed(venue: Venue) -> AsyncIterator[PriceFeed]:
  """The running price stream of `venue`; ask for it before building a client."""
  feed = PriceFeed()
  async with serve(feed.handler, '127.0.0.1', 0) as server:
    port = next(iter(server.sockets)).getsockname()[1]
    venue.prices_url = f'ws://127.0.0.1:{port}'
    yield feed


@dataclass(kw_only=True)
class Desk:
  """gTrade's order endpoints over one trader's orders and positions."""

  venue: Venue
  orders: dict[str, Row] = field(default_factory=dict[str, Row])
  """Every order, by its current id."""
  positions: list[Row] = field(default_factory=list[Row])
  """What the positions endpoint answers."""
  next_id: int = 5316911983139700
  status: str = 'filled'
  """What an order becomes when its hash is submitted."""
  reason: str | None = None
  final_id: str | None = None
  """The id an order gets when it lands, when not the predicted one."""
  mismatch: bool = False
  """Say of every reported hash that it was mined without creating an order."""
  close_price: str | None = '74504'
  """The price a close expects in its transaction; `None` for a call nobody knows."""

  def __post_init__(self):
    """Serve the account's reads and new orders."""
    self.venue.on('GET', f'{ACCOUNT}/positions', self.read_positions)
    self.venue.on('GET', f'{ACCOUNT}/orders', self.read_open)
    self.venue.on('GET', f'{ACCOUNT}/orders/history', self.read_history)
    self.venue.on('POST', '/orders', self.create)
    self.venue.answer('GET', f'/open-trades/{TRADER}', [])

  def hold(self, **changes: Json) -> Row:
    """Open a position, which can be closed."""
    row = position(**changes)
    self.positions.append(row)
    self.venue.on('POST', f'/positions/{row["id"]}/close', self.close)
    return row

  def read_positions(self, _: Call) -> Reply:
    """The positions."""
    return Reply(body={'data': self.positions})

  def read_open(self, _: Call) -> Reply:
    """The pending and resting orders."""
    rows = [row for row in self.orders.values() if row['status'] in ('pending', 'open')]
    return Reply(body={'data': rows})

  def read_history(self, _: Call) -> Reply:
    """The other orders, newest first."""
    rows = [
      row
      for row in reversed(self.orders.values())
      if row['status'] not in ('pending', 'open')
    ]
    return Reply(body={'data': rows, 'nextCursor': None})

  def add(self, row: Row) -> Row:
    """Keep an order and serve it under its id."""
    id = str(row['id'])
    self.orders[id] = row
    self.venue.on('GET', f'/orders/{id}', lambda _: self.read(id))
    self.venue.on('DELETE', f'/orders/{id}', lambda _: self.withdraw(id))
    self.venue.on('POST', f'/orders/{id}/submit', self.submit)
    return row

  def read(self, id: str) -> Reply:
    """One order."""
    if id in self.orders:
      return Reply(body=self.orders[id])
    else:
      return Reply(body=refusal('ORDER_NOT_FOUND'), status=404)

  def withdraw(self, id: str) -> Reply:
    """Withdraw a prepared order."""
    self.orders[id]['status'] = 'expired'
    return Reply(body={'order': self.orders[id], 'transaction': None})

  def write(self, **changes: Json) -> Reply:
    """Prepare an order."""
    self.next_id += 1
    row = self.add(order(id=str(self.next_id), **changes))
    return Reply(body=transaction_of(row), status=201)

  def create(self, call: Call) -> Reply:
    """Prepare an open, or answer the order that has the client id. Another order cannot
    take that id: not even the same one at another price."""
    for row in self.orders.values():
      if row['clientId'] == call.body['clientId']:
        if {key: row[key] for key in call.body} == call.body:
          return Reply(body=transaction_of(row))
        else:
          return Reply(body=refusal('IDEMPOTENCY_CONFLICT'), status=409)
    return self.write(**call.body)

  def close(self, call: Call) -> Reply:
    """Prepare the close of a position, whole when `size` covers what it shows. Without
    a `size` it takes that number, and refuses it past the market's 5 decimals."""
    id = call.path.split('/')[2]
    (held,) = [row for row in self.positions if row['id'] == id]
    shown = Decimal(str(held['size']))
    size = min(shown, Decimal(str(call.body.get('size', shown))))
    if 'size' not in call.body and round(shown, 5) != shown:
      return Reply(body=refusal('PRECISION_ERROR'), status=422)
    reply = self.write(
      market=held['market'],
      side=held['side'],
      size=str(size),
      slippage=call.body.get('slippage', '1'),
      price=None,
      reduceOnly=True,
    )
    if self.close_price is None:
      data = b'\0' * 36
    else:
      data = close_call(self.close_price, size=None if size == shown else str(size))
    assert isinstance(reply.body, dict) and isinstance(reply.body['transaction'], dict)
    reply.body['transaction']['data'] = delegated(data)
    return reply

  def answer_close(self, data: str, *, size: str):
    """Answer every close of the position with this transaction data."""
    self.next_id += 1
    row = order(
      id=str(self.next_id), price=None, slippage='1', size=size, reduceOnly=True
    )
    answer = transaction_of(self.add(row))
    assert isinstance(answer['transaction'], dict)
    answer['transaction']['data'] = data
    self.venue.answer('POST', f'/positions/{POSITION_ID}/close', answer)

  def submit(self, call: Call) -> Reply:
    """Move an order on: its transaction landed."""
    if self.mismatch:
      return Reply(body=refusal('SUBMISSION_MISMATCH'), status=422)
    hash = str(call.body['txHash'])
    return Reply(body={**self.land(call.path.split('/')[2], hash), 'txHash': hash})

  def land(self, id: str, hash: str) -> Row:
    """What the chain does with an order: it can have another id, and it is done. A filled
    one no longer shows `hash`, but that of the oracle's transaction, which filled it."""
    row = self.orders[id]
    row.update(txHash=hash, status=self.status, reason=self.reason)
    if self.status == 'filled':
      fill = order_fill(
        price=row['price'] or self.close_price, size=row['size'], positionId=None
      )
      row.update(fill=fill, txHash=fill['txHash'])
    if self.final_id is not None:
      del self.orders[id]
      row['id'] = self.final_id
      self.add(row)
    return row


def nonces(venue: Venue) -> list[int]:
  """The transaction numbers of every send, repeats included."""
  return [
    int(TypedTransaction.from_bytes(HexBytes(raw)).as_dict()['nonce'])
    for raw in venue.node.sent
  ]


def buy(
  qty: str = '0.001', price: str = '76000', client_order_id: str | None = None
) -> Order:
  """A market order for BTC/USD, 2% above its mark; a negative `qty` sells."""
  return {
    'type': 'MARKET',
    'qty': Decimal(qty),
    'price': Decimal(price),
    'client_order_id': client_order_id,
  }


def sell(
  qty: str = '0.001', price: str = '73000', client_order_id: str | None = None
) -> Order:
  """A market sell of BTC/USD, 2% below its mark."""
  return buy(f'-{qty}', price, client_order_id)


async def ready(venue: GTradeMarket, id: str = MARKET) -> GTradePerpMarket:
  """A market with a leverage set."""
  found = await venue.perp.market(id)
  await found.set_leverage(Decimal(10))
  return found


@pytest.fixture
def desk(venue: Venue) -> Desk:
  """The order endpoints of `venue`."""
  return Desk(venue=venue)


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch):
  """Wait less than against the real venue."""
  monkeypatch.setattr(lookup, 'POLL', 0.02)
  monkeypatch.setattr(lookup, 'SETTLE_WAIT', 0.3)
  monkeypatch.setattr(orders, 'POLL', 0.02)
  monkeypatch.setattr(orders, 'CANCEL_WAIT', 0.3)
  monkeypatch.setattr(orders, 'ID_WAIT', 0.2)
