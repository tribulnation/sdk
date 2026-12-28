"""GMX on localhost: one HTTP server for the API, the oracle, the indexer and a node, and a
WebSocket server for the stream. They answer with recorded rows, and about a wallet as
`wallet.py` says. The client under test is real."""

import asyncio
import copy
import json
import socket
import threading
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest
import pytest_asyncio
from tribulnation.gmx import GMXMarket, Report, polling
from tribulnation.gmx.core import Shared
from tribulnation.gmx.network import NETWORKS, VenueId
from tribulnation.gmx.market import cancels, depth, lookup, orders, transactions
from tribulnation.gmx.market.markets import GMXPerpMarket
from tribulnation.sdk.util import confirm
from typed_gmx import GMX
from typing_extensions import TypeAlias, TypedDict
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from .node import Node
from .wallet import KEY, Wallet

Json: TypeAlias = (
  "None | bool | int | float | str | Sequence['Json'] | Mapping[str, 'Json']"
)
"""A JSON value."""
Row = dict[str, Json]
"""One JSON object of an answer."""


class States(TypedDict):
  """The oracle's answer about sessions."""

  markets: list[Row]


class Levels(TypedDict):
  """A book's price and size pairs."""

  bids: list[list[str]]
  asks: list[list[str]]


Answers = TypedDict(
  'Answers',
  {
    'GET /v1/markets': list[Row],
    'GET /v1/markets/config': list[Row],
    'GET /v1/tokens': list[Row],
    'GET /v1/markets/tickers': list[Row],
    'GET /v1/pairs': list[Row],
    'GET /markets/state': States,
    'POST /graphql': Row,
  },
)
"""What one chain's services answer, by method and path."""
BookFrame = TypedDict('BookFrame', {'ch': str, 'originTs': int, 'data': Levels})
"""One frame of the stream; it has more fields."""


class MainnetAnswers(Answers):
  """Arbitrum's, the one chain with a book."""

  book: Levels
  """The answer to `GET /v1/markets/book`; it has more fields."""
  frame: BookFrame


class Recording(TypedDict):
  """Each venue's answers."""

  gmx: MainnetAnswers
  gmx_testnet: Answers


RECORDED: Recording = json.loads((Path(__file__).parent / 'recorded.json').read_text())
"""GMX's own answers on 2026-12-27, cut to a few markets, and one frame of its stream."""

ETH = 'arbitrum-usdc:ETH/USD [WETH-USDC]'
PEPE = 'arbitrum-usdc:kPEPE/USD [WETH-USDC]'
XRP = 'arbitrum-usdc:XRP/USD [WETH-USDC]'
"""The one without room to open."""
ETH_ADDRESS = '0x70d95587d40A2caf56bd97485aB3Eec10Bee6336'


def eth_row(rows: list[Row]) -> Row:
  """The row of ETH/USD, to edit."""
  return next(row for row in rows if row['marketTokenAddress'] == ETH_ADDRESS)


@dataclass(kw_only=True)
class Venue:
  """GMX's HTTP services and its stream, on localhost."""

  recorded: Recording = field(default_factory=lambda: copy.deepcopy(RECORDED))
  """What it answers now; a test edits it."""
  wallet: Wallet = field(default_factory=Wallet)
  """The one wallet there is; a test edits it."""
  node: Node = field(init=False)
  """The chain for the wallet's own transactions; a test edits it."""
  failing: dict[str, int] = field(default_factory=dict[str, int])
  """The status of each request it refuses, by method and path; 0 for no answer at all."""
  failing_after: dict[str, int] = field(default_factory=dict[str, int])
  """How many of each request it answers before it refuses the rest."""
  calls: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
  """Every request, by method and path, and its query or body."""
  subscriptions: list[tuple[ServerConnection, str]] = field(
    default_factory=list[tuple[ServerConnection, str]]
  )
  """The connection and channel of every subscription ever made."""
  connects: int = 0
  """How many times a client opened the stream."""
  down: bool = False
  """Whether the stream closes every new connection at once."""
  lock: threading.Lock = field(default_factory=threading.Lock)
  """One request changes the wallet at a time."""
  url: str = ''
  stream_url: str = ''

  def __post_init__(self):
    """Give the node the wallet."""
    self.node = Node(wallet=self.wallet)

  @property
  def answers(self) -> MainnetAnswers:
    """What Arbitrum answers now, to edit."""
    return self.recorded['gmx']

  def answer(
    self, venue: str, call: str, *, addresses: str | None, sent: str
  ) -> tuple[int, object]:
    """The status and body of the answer to one request."""
    if call == 'POST /graphql':
      recorded = 'distinct_on' in sent
    else:
      recorded = call in self.answers or call == 'GET /v1/markets/book'
    if recorded:
      return 200, self.replay(venue, call, addresses)
    elif call == 'POST /rpc' and '"eth_call"' not in sent:
      request = json.loads(sent)
      reply = self.node.answer(request['method'], request['params'])
      return 200, {'jsonrpc': '2.0', 'id': 1, **reply}
    else:
      return self.wallet.answer(call, sent)

  def replay(self, venue: str, call: str, addresses: str | None) -> object:
    """A recorded answer, to `addresses` only when it names them."""
    recorded = self.recorded['gmx_testnet' if venue == 'gmx_testnet' else 'gmx']
    if addresses is not None:
      rows = recorded['GET /v1/markets/tickers']
      return [row for row in rows if row['marketTokenAddress'] == addresses]
    elif call == 'GET /v1/markets/book':
      return self.answers['book']
    else:
      return dict[str, object](recorded)[call]

  def requests(self, path: str) -> list[str]:
    """The query or body of each request for a method and path."""
    return [sent for call, sent in self.calls if call == path]

  def market(
    self,
    venue: VenueId = 'gmx',
    *,
    private_key: str | None = None,
    address: str | None = None,
  ) -> GMXMarket:
    """The venue under test, over a real client of these servers."""
    client = GMX.new(
      private_key,
      public=private_key is None,
      rpc_url=f'{self.url}/{venue}/rpc',
      chain=NETWORKS[venue].chain,
      urls={
        'api': f'{self.url}/{venue}',
        'oracle': f'{self.url}/{venue}',
        'indexer': f'{self.url}/{venue}/graphql',
        'stream': self.stream_url,
      },
    )
    owner = address if private_key is None else client.address
    return GMXMarket(shared=Shared(client=client, venue_id=venue, address=owner))

  def report(self, address: str) -> Report:
    """A report of a wallet."""
    return Report(shared=self.market(address=address).shared)

  async def serve_stream(self, connection: ServerConnection):
    """Serve one connection as GMX does: an `ack` lists every channel it holds."""
    self.connects += 1
    if self.down:
      return
    held: list[str] = []
    with suppress(ConnectionClosed):
      async for message in connection:
        request = json.loads(message)
        (channel,) = request['channels']
        if request['op'] == 'subscribe':
          held.append(channel)
          self.subscriptions.append((connection, channel))
        else:
          held.remove(channel)
        await connection.send(json.dumps({'op': 'ack', 'channels': held}))

  async def push(self, *, best_ask: str | None = None):
    """Send the recorded book on the newest subscription, with another best ask price."""
    connection, channel = self.subscriptions[-1]
    frame = copy.deepcopy(self.answers['frame'])
    if best_ask is not None:
      frame['data']['asks'][0][0] = best_ask
    await connection.send(json.dumps({**frame, 'ch': channel}))

  async def restart(self):
    """Close every connection, as GMX does every 12 to 18 minutes."""
    for connection, _ in self.subscriptions:
      await connection.close(1012)

  async def subscribed(self, count: int):
    """Wait until there have been `count` subscriptions."""
    async with asyncio.timeout(5):
      while len(self.subscriptions) < count:
        await asyncio.sleep(0.005)


def handler_of(venue: Venue) -> type[BaseHTTPRequestHandler]:
  """The request handler that answers for `venue`."""

  class Handler(BaseHTTPRequestHandler):
    """Answers with the recording of the venue that starts the path."""

    def reply(self):
      """Answer one request."""
      url = urlsplit(self.path)
      _, id, path = url.path.split('/', 2)
      call = f'{self.command} /{path}'
      sent = self.rfile.read(int(self.headers.get('Content-Length') or 0)).decode()
      venue.calls.append((call, sent or url.query))
      status = venue.failing.get(call, 200)
      if len(venue.requests(call)) > venue.failing_after.get(call, 10**9):
        status = 500
      if status == 0:
        return
      body: object = {'error': {'message': 'refused'}}
      if status == 200:
        addresses = dict(parse_qsl(url.query)).get('addresses')
        with venue.lock:
          status, body = venue.answer(
            id, call, addresses=addresses, sent=sent or url.query
          )
      content = json.dumps(body).encode()
      self.send_response(status)
      self.send_header('Content-Type', 'application/json')
      self.send_header('Content-Length', str(len(content)))
      self.end_headers()
      self.wfile.write(content)

    do_GET = do_POST = reply

    def log_message(self, format: str, *args: object):
      """Stay quiet."""

  return Handler


@pytest.fixture(autouse=True)
def localhost_only(monkeypatch: pytest.MonkeyPatch):
  """Refuse every other host, so a URL left out fails instead of reaching GMX."""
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


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch):
  """Wait less than against the real venue."""
  monkeypatch.setattr(depth, 'REOPEN_DELAY', 0.01)
  monkeypatch.setattr(depth, 'GIVE_UP_AFTER', 0.2)
  monkeypatch.setattr(polling, 'POLL', 0.02)
  monkeypatch.setattr(lookup, 'POLL', 0.01)
  monkeypatch.setattr(lookup, 'SETTLE_WAIT', 0.2)
  monkeypatch.setattr(orders, 'CREATE_WAIT', 0.2)
  monkeypatch.setattr(transactions, 'POLL', 0.01)
  monkeypatch.setattr(transactions, 'MINE_WAIT', 0.2)
  monkeypatch.setattr(cancels, 'CANCEL_WAIT', 0.2)
  monkeypatch.setattr(confirm, 'FIRST_POLL', timedelta(milliseconds=5))


@pytest.fixture
def http() -> Iterator[Venue]:
  """A `Venue` that answers HTTP."""
  venue = Venue()
  server = ThreadingHTTPServer(('127.0.0.1', 0), handler_of(venue))
  thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01})
  thread.start()
  venue.url = f'http://127.0.0.1:{server.server_port}'
  yield venue
  server.shutdown()
  server.server_close()
  thread.join()


@pytest_asyncio.fixture
async def venue(http: Venue) -> AsyncIterator[Venue]:
  """A running `Venue`, its stream included."""
  async with serve(http.serve_stream, '127.0.0.1', 0) as server:
    port = next(iter(server.sockets)).getsockname()[1]
    http.stream_url = f'ws://127.0.0.1:{port}'
    yield http


@pytest_asyncio.fixture
async def gmx(venue: Venue) -> AsyncIterator[GMXMarket]:
  """GMX on Arbitrum, entered."""
  async with venue.market() as market:
    yield market


@pytest_asyncio.fixture
async def eth(gmx: GMXMarket) -> GMXPerpMarket:
  """ETH/USD on Arbitrum."""
  return await gmx.perp.market(ETH)


@pytest.fixture
def wallet(venue: Venue) -> Wallet:
  """The wallet of `trader`."""
  return venue.wallet


@pytest.fixture
def node(venue: Venue) -> Node:
  """The node of `trader`."""
  return venue.node


@pytest_asyncio.fixture
async def trader(venue: Venue) -> AsyncIterator[GMXPerpMarket]:
  """ETH/USD on Arbitrum with the wallet's key, at a leverage of 5."""
  async with venue.market(private_key=KEY) as market:
    eth = await market.perp.market(ETH)
    await eth.set_leverage(Decimal(5))
    yield eth
