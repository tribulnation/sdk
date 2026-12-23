"""Fake edgeX hosts on this machine, answering in edgeX's wire format; every connection
to any other host fails."""

import asyncio
import json
import re
import socket
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest
from typing_extensions import Any, Callable
from typed_edgex.core import client as typed_client
from websockets.asyncio.server import ServerConnection, serve

from tribulnation.edgex import EdgexMarket

SAMPLES: dict[str, Any] = json.loads(
  (Path(__file__).parent / 'samples.json').read_text()
)
"""One row of each kind: public ones as edgeX sent them on 2026-12-23, and the account's
as edgeX's API documentation shows them, on today's contract id. Account ids, keys and
some addresses are made up."""
CREDENTIALS = (
  'ACCOUNT_ID',
  'API_KEY',
  'API_SECRET',
  'PASSPHRASE',
  'SIGNER_PRIVATE_KEY',
)
KEYS: dict[str, Any] = {
  'trading_account_id': '42',
  'api_key': 'key',
  'api_secret': 'secret',
  'passphrase': 'phrase',
}
"""Made-up API credentials."""
SIGNER = '0x' + '11' * 32
"""A made-up signer key."""
TICKERS = 'ticker.all.1s'
"""The channel of every contract's ticker."""


class Refused(Exception):
  """Raised by an answer: edgeX refuses with this code and HTTP status. Without a code it
  is a page of a proxy, not an answer of edgeX."""

  def __init__(self, code: str | None, status: int = 400):
    super().__init__(code, status)
    self.code = code
    self.status = status


class Dropped(Exception):
  """Raised by an answer: the connection closes without one."""


def millis(time: datetime) -> str:
  """edgeX's wire form of a time."""
  return str(int(time.timestamp() * 1000))


def contract(id: str, name: str, **overrides: Any) -> dict[str, Any]:
  """A contract's metadata row."""
  [row] = SAMPLES['metadata']['contractList']
  return {**row, 'contractId': id, 'contractName': name, **overrides}


def book(
  start: int, end: int, *, bids: dict[str, str], asks: dict[str, str]
) -> dict[str, Any]:
  """BTCUSDC's book, or an update of it, from sizes by price."""
  return {
    'contractId': '30000001',
    'contractName': 'BTCUSDC',
    'level': 200,
    'depthType': 'SNAPSHOT',
    'startVersion': str(start),
    'endVersion': str(end),
    'bids': [{'price': p, 'size': s} for p, s in bids.items()],
    'asks': [{'price': p, 'size': s} for p, s in asks.items()],
  }


@dataclass
class FakeEdgex:
  """Both hosts: REST answers by endpoint, and what each channel sends on subscribing."""

  answers: dict[str, Callable[[dict[str, Any]], Any]] = field(
    default_factory=dict[str, Callable[[dict[str, Any]], Any]]
  )
  """The `data` each endpoint answers the query, or the body of a `POST`, with."""
  statuses: list[int] = field(default_factory=list[int])
  """Error statuses the next requests get instead of an answer."""
  requests: list[tuple[str, dict[str, Any]]] = field(
    default_factory=list[tuple[str, dict[str, Any]]]
  )
  """Each request's endpoint and query, or body."""
  channels: dict[str, list[tuple[str, list[dict[str, Any]]]]] = field(
    default_factory=dict[str, list[tuple[str, list[dict[str, Any]]]]]
  )
  """The `dataType` and rows of the messages each channel sends once subscribed."""
  frames: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
  """Each frame's type and channel."""
  sockets: list[ServerConnection] = field(default_factory=list[ServerConnection])
  """The public connections."""
  snapshots: bool = True
  """Whether an account stream starts with its snapshot."""
  accounts: list[ServerConnection] = field(default_factory=list[ServerConnection])
  """The account streams."""

  def asked(self, endpoint: str) -> list[dict[str, Any]]:
    """The queries or bodies sent to one endpoint."""
    return [query for name, query in self.requests if name == endpoint]

  async def http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    """Answer one request."""
    head = (await reader.readuntil(b'\r\n\r\n')).decode()
    url = urlsplit(head.split(' ')[1])
    endpoint = url.path.rsplit('/', 1)[1]
    query: dict[str, Any] = dict(parse_qsl(url.query))
    if head.startswith('POST'):
      [size] = re.findall(r'content-length: (\d+)', head.lower())
      query = json.loads(await reader.readexactly(int(size)))
    self.requests.append((endpoint, query))
    status = 200
    reply: dict[str, Any] = {'code': 'ERROR', 'msg': 'refused'}
    if self.statuses:
      status = self.statuses.pop(0)
    else:
      try:
        reply = {'code': 'SUCCESS', 'data': self.answers[endpoint](query)}
      except Refused as refusal:
        status = refusal.status
        reply = {'code': refusal.code} if refusal.code else {'error': 'proxy'}
      except Dropped:
        writer.close()
        return
    body = json.dumps(reply).encode()
    writer.write(
      f'HTTP/1.1 {status} X\r\ncontent-length: {len(body)}\r\n'
      'connection: close\r\n\r\n'.encode()
      + body
    )
    await writer.drain()
    writer.close()

  async def ws(self, connection: ServerConnection):
    """Acknowledge each frame, then send a subscribed channel its messages; an account
    stream takes no frame, and starts with its snapshot."""
    assert connection.request is not None
    if '/private/' in connection.request.path:
      self.accounts.append(connection)
      if self.snapshots:
        await self.event('Snapshot', order=[SAMPLES['order']])
    else:
      self.sockets.append(connection)
    async for raw in connection:
      frame = json.loads(raw)
      channel = frame['channel']
      self.frames.append((frame['type'], channel))
      await connection.send(
        json.dumps({'type': f'{frame["type"]}d', 'channel': channel})
      )
      if frame['type'] == 'subscribe':
        for data_type, rows in self.channels[channel]:
          await self.push(channel, data_type, rows)

  async def push(self, channel: str, data_type: str, rows: list[dict[str, Any]]):
    """Send one message on the newest connection."""
    content: dict[str, Any] = {'channel': channel, 'dataType': data_type, 'data': rows}
    await self.sockets[-1].send(
      json.dumps({'type': 'quote-event', 'channel': channel, 'content': content})
    )

  async def event(self, name: str, **records: list[dict[str, Any]]):
    """Send one account event on the newest account stream."""
    content: dict[str, Any] = {'event': name, 'version': 1, 'time': 1798041600000}
    await self.accounts[-1].send(
      json.dumps({'type': 'trade-event', 'content': {**content, 'data': records}})
    )


def paged(edgex: FakeEdgex, endpoint: str, pages: list[list[dict[str, Any]]]):
  """Serve `pages`, each naming the next one's index as its token."""

  def answer(query: dict[str, Any]) -> Any:
    """The page asked for."""
    i = int(query.get('offsetData', 0))
    token = str(i + 1) if i + 1 < len(pages) else ''
    return {'dataList': pages[i], 'nextPageOffsetData': token}

  edgex.answers[endpoint] = answer


@pytest.fixture(autouse=True)
def only_this_machine(monkeypatch: pytest.MonkeyPatch):
  """Refuse every other host, and keep real credentials out."""
  resolve = socket.getaddrinfo

  def local(host: Any, *args: Any, **kwargs: Any) -> Any:
    """`socket.getaddrinfo`, for this machine only."""
    if host not in ('127.0.0.1', b'127.0.0.1'):
      raise OSError(f'A test tried to reach {host!r}')
    return resolve(host, *args, **kwargs)

  monkeypatch.setattr(socket, 'getaddrinfo', local)
  for name in CREDENTIALS:
    monkeypatch.delenv(f'EDGEX_{name}', raising=False)


@pytest.fixture
async def edgex(monkeypatch: pytest.MonkeyPatch):
  """The fake hosts, listing BTCUSDC, ETHUSDC and the hidden OLDUSDC; new clients use
  them."""
  fake = FakeEdgex()
  metadata: dict[str, Any] = {
    **SAMPLES['metadata'],
    'contractList': [
      contract('30000001', 'BTCUSDC'),
      contract('30000002', 'ETHUSDC', fundingRateIntervalMin='60'),
      contract('30000003', 'OLDUSDC', enableDisplay=False, enableOpenPosition=False),
    ],
  }
  fake.answers['getMetaData'] = lambda query: metadata
  server = await asyncio.start_server(fake.http, '127.0.0.1', 0)
  async with server, serve(fake.ws, '127.0.0.1', 0) as ws:
    http_port = server.sockets[0].getsockname()[1]
    ws_port = next(iter(ws.sockets)).getsockname()[1]
    monkeypatch.setattr(typed_client, 'API_URL', f'http://127.0.0.1:{http_port}')
    monkeypatch.setattr(typed_client, 'ASSET_URL', f'http://127.0.0.1:{http_port}')
    monkeypatch.setattr(typed_client, 'STREAM_URL', f'ws://127.0.0.1:{ws_port}')
    yield fake


@pytest.fixture
async def exchange(edgex: FakeEdgex):
  """The perpetual exchange of a public venue on the fake hosts."""
  async with EdgexMarket.new(public=True) as venue:
    yield await venue.perp_exchange('perp')


@pytest.fixture
async def account(edgex: FakeEdgex):
  """The perpetual exchange of a made-up account that can sign, on the fake hosts."""
  async with EdgexMarket.new(
    **KEYS, signer_private_key=SIGNER, account_id='main'
  ) as venue:
    yield await venue.perp_exchange('perp')
