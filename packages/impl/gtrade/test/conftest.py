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
from hexbytes import HexBytes
from tribulnation.gtrade import GTradeMarket, Report, sender
from tribulnation.gtrade.core import Shared
from tribulnation.gtrade.market import lookup, orders
from tribulnation.gtrade.market.markets import GTradePerpMarket
from tribulnation.sdk.market import Order
from typed_gtrade import GTrade
from typed_gtrade.core import abi
from websockets.asyncio.server import ServerConnection, serve

from .chain import Chain
from .rows import (
  AGENT_KEY,
  Json,
  MARKET,
  Row,
  TRADER,
  collaterals,
  markets,
  price,
  refusal,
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


@dataclass(kw_only=True)
class Venue:
  """gTrade's HTTP services and an Arbitrum node, on one localhost server.

  It answers what a test sets, and 404 with `NO_ANSWER` anything else. Paths have the
  service's own form: `/markets`, `/account/<address>/positions`, `/orders`, `/info`,
  `/trading-variables/collaterals`, `/api/trading-history/24h`.
  """

  calls: list[Call] = field(default_factory=list[Call])
  """Every request but the node's, in order."""
  node: Chain = field(default_factory=Chain)
  answers: dict[tuple[str, str], Callable[[Call], Reply]] = field(
    default_factory=dict[tuple[str, str], Callable[[Call], Reply]]
  )
  """How to answer each method and path."""
  busy: threading.Lock = field(default_factory=threading.Lock)
  """The node answers one call at a time."""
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
      return self.ask_node(call)
    self.calls.append(call)
    answer = self.answers.get((call.method, call.path))
    if answer is None:
      return Reply(body=refusal('NO_ANSWER'), status=404)
    else:
      return answer(call)

  def ask_node(self, call: Call) -> Reply:
    """Answer one JSON-RPC call."""
    method, params = call.body['method'], call.body['params']
    assert isinstance(method, str) and isinstance(params, list)
    error: Row
    try:
      with self.busy:
        result = self.node.answer(method, params)
    except ConnectionError:
      return Reply(body=None, status=502)
    except ReferenceError as reverted:
      data = '0x' + abi.selector(f'{reverted}()').hex()
      error = {'code': 3, 'message': 'execution reverted', 'data': data}
    except ValueError as refused:
      error = {'code': -32000, 'message': str(refused)}
    else:
      return Reply(body={'jsonrpc': '2.0', 'id': 1, 'result': result})
    return Reply(body={'jsonrpc': '2.0', 'id': 1, 'error': error})

  def shared(
    self,
    *,
    address: str | None = TRADER,
    agent_private_key: str | None = None,
    api_key: str | None = None,
    account_id: str | None = None,
    max_order_usd: Decimal | None = None,
    max_leverage: Decimal | None = None,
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
      max_order_usd=max_order_usd,
      max_leverage=max_leverage,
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
  venue.answer('GET', '/trading-variables/collaterals', collaterals())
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


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch):
  """Wait less than against the real venue."""
  monkeypatch.setattr(lookup, 'POLL', 0.01)
  monkeypatch.setattr(lookup, 'MAX_POLL', 0.02)
  monkeypatch.setattr(lookup, 'SETTLE_WAIT', 0.3)
  monkeypatch.setattr(orders, 'CANCEL_WAIT', 0.3)
  monkeypatch.setattr(sender, 'RETRY_DELAY', 0)
