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
from typing_extensions import Any, AsyncIterator
from websockets.asyncio.server import ServerConnection, serve

from tribulnation.ondo_perps import OndoPerpsMarket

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

FIRST_TRADE = datetime(2026, 9, 18, tzinfo=timezone.utc)
"""When every market first traded."""

ACKNOWLEDGED = {
  'login': 'loggedIn',
  'subscribe': 'subscribed',
  'unsubscribe': 'unsubscribed',
}
"""What the venue calls each WebSocket request once done."""


def iso(time: datetime) -> str:
  """A time as Ondo Perps writes it."""
  return time.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def milliseconds(time: str) -> int:
  """A time as Ondo Perps writes it, in milliseconds."""
  return int(datetime.fromisoformat(time).timestamp() * 1000)


class Fake:
  """What the venue answers, which a test can change, and what it was asked."""

  def __init__(self):
    self.replies: dict[str, Any] = {
      path: json.loads((FIXTURES / f'{name}.json').read_text())
      for path, name in RECORDED.items()
    }
    self.rows: dict[str, list[dict[str, Any]]] = {}
    """The rows of each paged history, newest first."""
    self.failures: deque[tuple[int, Any]] = deque()
    """The status and body the next requests fail with."""
    self.requests: list[tuple[str, dict[str, str]]] = []
    """Every request: its path and its query."""
    self.lost: set[str] = set()
    """Writes, by method and path, that are done but whose reply never arrives."""
    self.writes: list[tuple[str, dict[str, Any]]] = []
    """Every write: its method and path, and its body."""
    self.paid: list[datetime] = []
    """When funding was paid, newest first."""
    self.frames: list[dict[str, Any]] = []
    """WebSocket messages received, pings left out."""
    self.sockets: list[ServerConnection] = []
    """Open WebSocket connections."""

  def asked(self, path: str) -> list[dict[str, str]]:
    """The query of every request to `path`."""
    return [query for asked, query in self.requests if asked == path]

  def fail(self, status: int, code: str | None = None):
    """Refuse one more request with `status`, and the venue's error `code` if any."""
    coded = {} if code is None else {'error_code': code}
    self.failures.append((status, {'success': False, 'error': 'refused', **coded}))

  def write(self, path: str, body: dict[str, Any]) -> tuple[int, Any]:
    """The status and body of one write, from `replies` under its method and path."""
    self.writes.append((path, body))
    if self.failures:
      return self.failures.popleft()
    else:
      return 200, self.replies[path]

  def answer(self, path: str, query: dict[str, str]) -> tuple[int, Any]:
    """The status and body of one read."""
    if self.failures:
      return self.failures.popleft()
    elif path.endswith('/history'):
      return self.candles(path, query)
    elif path == '/v1/perps/funding_rate_history':
      return 200, self.funding(query)
    elif path in self.rows:
      return 200, self.page(self.rows[path], query)
    else:
      return 200, self.replies[path]

  def candles(self, path: str, query: dict[str, str]) -> tuple[int, Any]:
    """Every bar from the one containing `from` to the last before `to`, opened or not,
    and on spot one more: at most 5000, and none for a market the venue does not know.
    Prices are zero before the first trade."""
    width = 86400 if query['resolution'] == '1D' else 60 * int(query['resolution'])
    first = int(query['from']) // width
    count = -(-int(query['to']) // width) - first + ('spot' in path)
    if count > 5000:
      return 400, {'s': 'error', 'errmsg': 'maximal number of bars exceeded (5000)'}
    if query['symbol'] not in ('BTCUSD.P', 'SPYUSDC'):
      count = 0
    times = [(first + i) * width for i in range(count)]
    traded = [time >= FIRST_TRADE.timestamp() for time in times]
    return 200, {
      's': 'ok',
      't': times,
      'o': [1 * t for t in traded],
      'h': [4.1 * t for t in traded],
      'l': [0.5 * t for t in traded],
      'c': [2 * t for t in traded],
      'v': [10 * t for t in traded],
    }

  def funding(self, query: dict[str, str]) -> Any:
    """One page of paid rates, newest first."""
    rows = [
      {'market': query['market'], 'time': iso(time), 'fundingRate': '0.0000063'}
      for time in self.paid
    ]
    return self.page(rows, query)

  def page(self, rows: list[dict[str, Any]], query: dict[str, str]) -> Any:
    """One page of the `rows` from `startTime` until before `endTime`, whole milliseconds;
    the cursor is a position in the list."""
    first, last = query.get('startTime'), query.get('endTime')
    if first is not None and last is not None:
      rows = [r for r in rows if int(first) <= milliseconds(r['time']) < int(last)]
    at, size = int(query.get('cursor') or 0), int(query['limit'])
    after = str(at + size) if at + size < len(rows) else ''
    info = {'prevCursor': '', 'nextCursor': after}
    return {'success': True, 'result': rows[at : at + size], 'pageInfo': info}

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

  async def push(self, channel: str, *rows: dict[str, Any], sequence: int = 1):
    """Push `rows` on `channel` of the last connection, numbered `sequence`."""
    update: dict[str, Any] = {
      'type': 'update',
      'channel': channel,
      'sequence': sequence,
      'data': rows,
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
      self.reply(*fake.answer(url.path, query))

    def do_POST(self):
      """Answer one write."""
      url = urlsplit(self.path)
      sent = self.rfile.read(int(self.headers.get('Content-Length') or 0))
      body = json.loads(sent) if sent else dict(parse_qsl(url.query))
      path = f'{self.command} {url.path}'
      answer = fake.write(path, body)
      if path in fake.lost:
        self.close_connection = True
      else:
        self.reply(*answer)

    do_DELETE = do_POST

    def reply(self, status: int, body: Any):
      """Send one answer."""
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


def connect(venue: OndoPerpsMarket, served: tuple[Fake, str, str]) -> OndoPerpsMarket:
  """Point a venue at the stand-in."""
  client = venue.shared.client
  client.api.base_url = served[1]
  client.streams_client.socket.url = served[2]
  return venue


@pytest_asyncio.fixture
async def venue(served: tuple[Fake, str, str]) -> AsyncIterator[OndoPerpsMarket]:
  """The venue on an account with an API key."""
  account = OndoPerpsMarket.new(api_key='key', api_secret='secret')
  async with connect(account, served) as venue:
    yield venue


@pytest_asyncio.fixture
async def public(served: tuple[Fake, str, str]) -> AsyncIterator[OndoPerpsMarket]:
  """The venue without credentials."""
  async with connect(OndoPerpsMarket.new(public=True), served) as venue:
    yield venue


PERP_ORDERS = '/v1/perps/orders'
SPOT_ORDERS = '/v1/spot/orders'


def order_row(id: str = 'A1', **changes: Any) -> dict[str, Any]:
  """A resting perpetual buy, as recorded on the sandbox on 2026-12-27."""
  row: dict[str, Any] = {
    'orderId': id,
    'side': 'buy',
    'price': '1400',
    'size': '0.002',
    'market': 'BTC-USD.P',
    'filledSize': '0',
    'lastFillSize': '0',
    'filledCost': '0',
    'fee': '0',
    'status': 'open',
    'createdAt': '2026-12-27T10:20:28.501121116Z',
    'updatedAt': '2026-12-27T10:20:28.501121116Z',
    'type': 'limit',
    'timeInForce': 'GTC',
  }
  return row | changes


def fill_row(id: str, time: datetime, **changes: Any) -> dict[str, Any]:
  """A perpetual buy's fill, as recorded on the sandbox on 2026-12-27."""
  row: dict[str, Any] = {
    'id': id,
    'orderId': 'A1',
    'market': 'BTC-USD.P',
    'price': '1596.3',
    'size': '0.002',
    'side': 'buy',
    'direction': 'openLong',
    'filledCost': '3.1926',
    'fee': '0.001117',
    'pnl': '0',
    'time': iso(time),
    'isMaker': False,
  }
  return row | changes


def result(value: Any) -> dict[str, Any]:
  """A successful reply holding `value`."""
  return {'success': True, 'result': value}


def hours(count: int, *, last: datetime) -> list[datetime]:
  """`count` hourly times, newest first, each stamped a moment after the hour."""
  late = timedelta(milliseconds=208)
  return [last - timedelta(hours=i) + late for i in range(count)]
