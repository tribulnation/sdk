"""A stand-in Ondo Perps on this machine, answering the real client over HTTP and
WebSocket with replies recorded on 2026-12-26, cut to a few markets."""

import json
from collections import deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qsl, urlsplit

import pytest
import pytest_asyncio
from typed_ondo_perps import OndoPerps
from typing_extensions import Any, AsyncIterator
from websockets.asyncio.server import ServerConnection, serve

from tribulnation.ondo_perps import OndoPerpsMarket
from tribulnation.ondo_perps.core import Shared

FIXTURES = Path(__file__).parent / 'fixtures'
RECORDED = {
  '/v1/markets': 'markets',
  '/v1/perps/fee_tiers': 'tiers',
  '/v1/perps/fee_tier': 'account_tier',
  '/v1/perps/contracts': 'contracts',
  '/v1/perps/mark_prices': 'mark_prices',
  '/v1/perps/funding_rates': 'next_funding',
  '/v1/perps/leverage': 'leverage',
  '/v1/perps/depth': 'depth',
  '/v1/spot/depth': 'spot_depth',
  '/v1/spot/ticker': 'spot_tickers',
}
"""The recorded reply of each path."""

ACKNOWLEDGED = {
  'login': 'loggedIn',
  'subscribe': 'subscribed',
  'unsubscribe': 'unsubscribed',
}
"""What the venue calls each WebSocket request once done."""


def iso(time: datetime) -> str:
  """A time as Ondo Perps writes it."""
  return time.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


class Fake:
  """What the venue answers, which a test can change, and what it was asked."""

  def __init__(self):
    self.replies: dict[str, Any] = {
      path: json.loads((FIXTURES / f'{name}.json').read_text())
      for path, name in RECORDED.items()
    }
    self.failures: deque[int] = deque()
    """HTTP statuses the next requests fail with."""
    self.requests: list[tuple[str, dict[str, str]]] = []
    """Every request: its path and its query."""
    self.paid: list[datetime] = []
    """When funding was paid, newest first."""
    self.frames: list[dict[str, Any]] = []
    """WebSocket messages received, pings left out."""
    self.sockets: list[ServerConnection] = []
    """Open WebSocket connections."""

  def asked(self, path: str) -> list[dict[str, str]]:
    """The query of every request to `path`."""
    return [query for asked, query in self.requests if asked == path]

  def answer(self, path: str, query: dict[str, str]) -> tuple[int, Any]:
    """The status and body of one request."""
    if self.failures:
      return self.failures.popleft(), {'success': False, 'error': 'down'}
    elif path.endswith('/candles'):
      return self.candles(query)
    elif path == '/v1/perps/funding_rate_history':
      return 200, self.funding(query)
    else:
      return 200, self.replies[path]

  def candles(self, query: dict[str, str]) -> tuple[int, Any]:
    """Every bar from the one containing `from` to the first at or after `to`, at most
    5000, as the venue counts them."""
    width = 86400 if query['resolution'] == '1D' else 60 * int(query['resolution'])
    first = int(query['from']) // width
    last = -(-int(query['to']) // width)
    if last - first + 1 > 5000:
      return 400, {'success': False, 'error': 'maximal number of bars exceeded (5000)'}
    bars = [
      {
        'startTime': iso(datetime.fromtimestamp(i * width, timezone.utc)),
        'open': '1',
        'high': '4',
        'low': '0.5',
        'close': '2',
        'volume': '10',
      }
      for i in range(first, last + 1)
    ]
    return 200, {'success': True, 'result': bars}

  def funding(self, query: dict[str, str]) -> Any:
    """One page of paid rates, newest first; the cursor is a position in the list."""
    at, size = int(query.get('cursor') or 0), int(query['limit'])
    rows = [
      {'market': query['market'], 'time': iso(time), 'fundingRate': '0.0000063'}
      for time in self.paid[at : at + size]
    ]
    after = str(at + size) if at + size < len(self.paid) else ''
    page = {'prevCursor': '', 'nextCursor': after}
    return {'success': True, 'result': rows, 'pageInfo': page}

  async def handle(self, ws: ServerConnection):
    """Serve one WebSocket connection: acknowledge everything."""
    self.sockets.append(ws)
    async for raw in ws:
      frame = json.loads(raw)
      if frame['op'] == 'ping':
        await ws.send('{"type":"pong"}')
      else:
        self.frames.append(frame)
        channel = {'channel': frame['channel']} if 'channel' in frame else {}
        await ws.send(json.dumps({'type': ACKNOWLEDGED[frame['op']], **channel}))

  async def push(self, channel: str, *books: dict[str, Any]):
    """Push `books` on `channel` of the last connection."""
    update: dict[str, Any] = {
      'type': 'update',
      'channel': channel,
      'sequence': 1,
      'data': books,
    }
    await self.sockets[-1].send(json.dumps(update))


@pytest_asyncio.fixture
async def served() -> AsyncIterator[tuple[Fake, str, str]]:
  """A running `Fake`, with its HTTP and WebSocket URLs."""
  fake = Fake()

  class Handler(BaseHTTPRequestHandler):
    """Records a request and sends the answer."""

    def do_GET(self):
      """Answer one read."""
      url = urlsplit(self.path)
      query = dict(parse_qsl(url.query))
      fake.requests.append((url.path, query))
      status, body = fake.answer(url.path, query)
      payload = json.dumps(body).encode()
      self.send_response(status)
      self.send_header('Content-Length', str(len(payload)))
      self.end_headers()
      self.wfile.write(payload)

    def log_message(self, format: str, *args: Any):
      """Stay quiet."""

  http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
  Thread(target=http.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
  async with serve(fake.handle, '127.0.0.1', 0) as ws:
    port = next(iter(ws.sockets)).getsockname()[1]
    yield fake, f'http://127.0.0.1:{http.server_port}', f'ws://127.0.0.1:{port}'
  http.shutdown()
  http.server_close()


@pytest.fixture
def fake(served: tuple[Fake, str, str]) -> Fake:
  """The stand-in venue."""
  return served[0]


def connect(client: OndoPerps, served: tuple[Fake, str, str]) -> OndoPerpsMarket:
  """The SDK venue of `client`, pointed at the stand-in."""
  client.api.base_url = served[1]
  client.streams_client.socket.url = served[2]
  return OndoPerpsMarket(shared=Shared(client=client))


@pytest_asyncio.fixture
async def venue(served: tuple[Fake, str, str]) -> AsyncIterator[OndoPerpsMarket]:
  """The venue on an account with an API key."""
  client = OndoPerps.new(api_key='key', api_secret='secret')
  async with connect(client, served) as venue:
    yield venue


@pytest_asyncio.fixture
async def public(served: tuple[Fake, str, str]) -> AsyncIterator[OndoPerpsMarket]:
  """The venue without credentials."""
  async with connect(OndoPerps.new(public=True), served) as venue:
    yield venue


def hours(count: int, *, last: datetime) -> list[datetime]:
  """`count` hourly times, newest first, each stamped a moment after the hour."""
  late = timedelta(milliseconds=208)
  return [last - timedelta(hours=i) + late for i in range(count)]
