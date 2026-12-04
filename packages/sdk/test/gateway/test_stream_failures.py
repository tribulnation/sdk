"""Stream failure logging: one shared cause costs one traceback, not one per stream."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing_extensions import Any, AsyncContextManager, cast
import asyncio
import logging

from aiohttp import web
import pytest

from tribulnation.sdk import Market, TradingMarkets
from tribulnation.sdk.core.exc import NetworkError
from tribulnation.sdk.gateway import codec
from tribulnation.sdk.gateway import server
from tribulnation.sdk.gateway.server import Gateway, gateway_app, log as server_log
from tribulnation.sdk.gateway.stream_failures import StreamFailureLog, root_cause
from tribulnation.sdk.market import Book

LOGGER = server_log.name


class FakeWebSocket:
  """Collects what the gateway sends."""

  closed = False

  def __init__(self):
    self.sent: list[codec.ServerMsg] = []

  async def send_bytes(self, data: bytes):
    """Decode and keep one server frame."""
    self.sent.append(codec.decode_server(data))


class FailingMarket:
  """A market whose depth stream fails, like a subscription on a dropped venue socket."""

  def __init__(self, root: BaseException, *, cleanup_bug: bool = False):
    self.root = root
    self.cleanup_bug = cleanup_bug

  @asynccontextmanager
  async def depth_stream(self, **kwargs: Any):
    """Subscribe; the stream raises `root` wrapped the way the SDK wraps venue errors."""

    async def gen() -> AsyncIterator[Book]:
      try:
        try:
          raise self.root
        except Exception as e:
          raise NetworkError('socket closed') from e
      finally:
        if self.cleanup_bug:
          {}['subscription']
      yield  # pragma: no cover

    yield gen()


class FailingGateway(Gateway):
  """Serves one `FailingMarket` per market id."""

  def __init__(self, markets: dict[str, FailingMarket], *, window: float = 3600.0):
    super().__init__(cast(Any, None))
    self.failing = markets
    self._failures = StreamFailureLog(server_log, window=window)

  async def _market(self, market_id: str) -> Market:
    return cast(Market, self.failing[market_id])


async def fail_streams(gateway: Gateway, ws: FakeWebSocket, market_ids: list[str]):
  """Run one depth stream per market id until each has failed."""
  sub_tasks: dict[str, asyncio.Task[None]] = {}
  for i, market_id in enumerate(market_ids):
    req = codec.DepthStreamReq(id=f's{i:07d}', market_id=market_id)
    sub_tasks[req.id] = asyncio.create_task(
      gateway._stream(cast(Any, ws), req, sub_tasks)
    )
  await asyncio.gather(*sub_tasks.values())
  assert sub_tasks == {}


def tracebacks(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
  """The gateway's records that carry a traceback."""
  return [r for r in caplog.records if r.name == LOGGER and r.exc_info]


def summaries(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
  """The gateway's burst summary records."""
  return [
    r
    for r in caplog.records
    if r.name == LOGGER and r.levelno == logging.WARNING and 'more streams' in r.message
  ]


def ends(ws: FakeWebSocket) -> list[codec.EndMsg]:
  """The end messages sent, in order."""
  return [m for m in ws.sent if isinstance(m, codec.EndMsg)]


def wrapped(root: BaseException) -> NetworkError:
  """`NetworkError` raised from `root`, the way the SDK wraps a venue error."""
  try:
    raise NetworkError('socket closed') from root
  except NetworkError as e:
    return e


def test_root_cause_follows_cause_and_context():
  root = ConnectionError('closed')
  try:
    try:
      raise root
    except ConnectionError as e:
      raise NetworkError('wrapped') from e
  except NetworkError as wrapped:
    try:
      raise RuntimeError('while handling')
    except RuntimeError as outer:
      assert root_cause(outer) is root
  try:
    try:
      raise root
    except ConnectionError:
      raise ValueError('hidden') from None
  except ValueError as e:
    assert e.__context__ is root
    assert root_cause(e) is e


def test_root_cause_stops_on_a_cycle():
  a, b = ValueError('a'), ValueError('b')
  a.__context__, b.__context__ = b, a
  assert root_cause(a) is b


@pytest.mark.asyncio
async def test_shared_cause_logs_one_traceback_and_one_summary(
  caplog: pytest.LogCaptureFixture,
):
  caplog.set_level(logging.DEBUG, logger=LOGGER)
  root = ConnectionError('venue socket closed')
  gateway = FailingGateway({'m': FailingMarket(root)})
  ws = FakeWebSocket()

  await fail_streams(gateway, ws, ['m'] * 300)

  assert len(tracebacks(caplog)) == 1
  assert summaries(caplog) == []
  gateway._failures.close()
  [summary] = summaries(caplog)
  assert summary.message.startswith('299 more streams failed with NetworkError')
  assert 'ConnectionError: venue socket closed' in summary.message
  assert 's0000001' in summary.message and summary.message.endswith(', ...')
  folded = [
    r
    for r in caplog.records
    if r.levelno == logging.DEBUG and 'same cause' in r.message
  ]
  assert len(folded) == 299
  assert gateway._failures.bursts == {}

  sent = ends(ws)
  assert sorted(m.id for m in sent) == [f's{i:07d}' for i in range(300)]
  assert all(m.exc == 'NetworkError' and m.error == 'socket closed' for m in sent)


@pytest.mark.asyncio
async def test_window_end_logs_the_summary(caplog: pytest.LogCaptureFixture):
  failures = StreamFailureLog(server_log, window=0.05)
  root = ConnectionError('closed')
  for i in range(3):
    failures.failed(f's{i}', wrapped(root))

  assert summaries(caplog) == []
  await asyncio.sleep(0.1)
  [summary] = summaries(caplog)
  assert summary.message.startswith('2 more streams failed with NetworkError')
  assert failures.bursts == {}


@pytest.mark.asyncio
async def test_other_error_while_handling_shared_cause_keeps_its_traceback(
  caplog: pytest.LogCaptureFixture,
):
  root = ConnectionError('venue socket closed')
  gateway = FailingGateway(
    {'ok': FailingMarket(root), 'bug': FailingMarket(root, cleanup_bug=True)}
  )
  ws = FakeWebSocket()

  await fail_streams(gateway, ws, ['ok', 'bug', 'ok'])
  gateway._failures.close()

  [first, bug] = tracebacks(caplog)
  assert first.exc_info and first.exc_info[0] is NetworkError
  assert bug.exc_info and bug.exc_info[0] is KeyError
  [summary] = summaries(caplog)
  assert summary.message.startswith('1 more streams failed with NetworkError')
  assert sorted(str(m.exc) for m in ends(ws)) == [
    'KeyError',
    'NetworkError',
    'NetworkError',
  ]


@pytest.mark.asyncio
async def test_two_causes_each_log_a_traceback(caplog: pytest.LogCaptureFixture):
  a = FailingMarket(ConnectionError('socket a closed'))
  b = FailingMarket(ConnectionError('socket b closed'))
  gateway = FailingGateway({'a': a, 'b': b})
  ws = FakeWebSocket()

  await fail_streams(gateway, ws, ['a', 'b'] * 50)
  gateway._failures.close()

  assert len(tracebacks(caplog)) == 2
  assert sorted(r.message.split(' (')[0] for r in summaries(caplog)) == [
    '49 more streams failed with NetworkError, same cause as [s0000000]',
    '49 more streams failed with NetworkError, same cause as [s0000001]',
  ]
  assert len(ends(ws)) == 100


@pytest.mark.asyncio
async def test_lookalike_causes_are_not_folded(caplog: pytest.LogCaptureFixture):
  gateway = FailingGateway(
    {f'm{i}': FailingMarket(ConnectionError('closed')) for i in range(3)}
  )
  ws = FakeWebSocket()

  await fail_streams(gateway, ws, ['m0', 'm1', 'm2'])
  gateway._failures.close()

  assert len(tracebacks(caplog)) == 3
  assert summaries(caplog) == []


@pytest.mark.asyncio
async def test_failures_far_apart_each_log_a_traceback(
  caplog: pytest.LogCaptureFixture,
):
  shared = FailingMarket(ConnectionError('closed'))
  gateway = FailingGateway(
    {'shared': shared, 'other': FailingMarket(ValueError('bad frame'))}, window=0.05
  )
  ws = FakeWebSocket()

  await fail_streams(gateway, ws, ['shared'])
  await asyncio.sleep(0.1)
  await fail_streams(gateway, ws, ['other'])
  await asyncio.sleep(0.1)
  await fail_streams(gateway, ws, ['shared'])

  assert len(tracebacks(caplog)) == 3
  assert summaries(caplog) == []
  assert len(ends(ws)) == 3


@pytest.mark.asyncio
async def test_tracked_causes_are_bounded(caplog: pytest.LogCaptureFixture):
  failures = StreamFailureLog(server_log, window=3600.0, max_bursts=4)
  roots = [ConnectionError(str(i)) for i in range(10)]

  for i, root in enumerate(roots):
    failures.failed(f's{i}', root)
  assert len(failures.bursts) == 4
  for i, root in enumerate(roots):
    failures.failed(f't{i}', root)
  failures.close()

  # The four tracked causes fold their repeat; the six untracked ones log it in full.
  assert len(tracebacks(caplog)) == 16
  assert len(summaries(caplog)) == 4
  assert failures.bursts == {}


@dataclass
class NoVenuesSDK(TradingMarkets):
  """An SDK with no venues and no resources."""

  async def venues(self) -> list[str]:
    """List no venues."""
    return []

  async def venue(self, id: str, /) -> Any:
    """Reject venue access."""
    raise NotImplementedError

  def resources(self) -> list[AsyncContextManager[object]]:
    """Own nothing."""
    return []


@pytest.mark.asyncio
async def test_app_cleanup_logs_pending_summaries(
  caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
):
  logs: list[StreamFailureLog] = []

  def make(log: logging.Logger) -> StreamFailureLog:
    """Build the gateway's failure log with a long window and keep it."""
    logs.append(StreamFailureLog(log, window=3600.0))
    return logs[-1]

  monkeypatch.setattr(server, 'StreamFailureLog', make)
  runner = web.AppRunner(gateway_app(NoVenuesSDK()))
  await runner.setup()
  [failures] = logs
  root = ConnectionError('closed')
  failures.failed('s0', wrapped(root))
  failures.failed('s1', wrapped(root))
  assert summaries(caplog) == []

  await runner.cleanup()

  assert len(summaries(caplog)) == 1
  assert failures.bursts == {}
