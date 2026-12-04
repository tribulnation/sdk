"""Stream failure logging: one shared cause costs one traceback, not one per stream."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing_extensions import Any, cast
import asyncio
import logging

import pytest

from tribulnation.sdk import Market
from tribulnation.sdk.core.exc import NetworkError
from tribulnation.sdk.gateway import codec
from tribulnation.sdk.gateway.server import Gateway, log as server_log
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

  def __init__(self, root: BaseException):
    self.root = root

  @asynccontextmanager
  async def depth_stream(self, **kwargs: Any):
    """Subscribe; the stream raises `root` wrapped the way the SDK wraps venue errors."""

    async def gen() -> AsyncIterator[Book]:
      try:
        raise self.root
      except Exception as e:
        raise NetworkError('socket closed') from e
      yield  # pragma: no cover

    yield gen()


class FailingGateway(Gateway):
  """Serves one `FailingMarket` per market id."""

  def __init__(self, markets: dict[str, FailingMarket], *, window: float = 5.0):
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
    raise ValueError('hidden') from None
  except ValueError as e:
    assert root_cause(e) is e


@pytest.mark.asyncio
async def test_shared_cause_logs_one_traceback_and_one_summary(
  caplog: pytest.LogCaptureFixture,
):
  caplog.set_level(logging.DEBUG, logger=LOGGER)
  root = ConnectionError('venue socket closed')
  gateway = FailingGateway({'m': FailingMarket(root)}, window=0.05)
  ws = FakeWebSocket()

  await fail_streams(gateway, ws, ['m'] * 300)

  assert len(tracebacks(caplog)) == 1
  assert summaries(caplog) == []
  await asyncio.sleep(0.1)
  [summary] = summaries(caplog)
  assert summary.message.startswith('299 more streams failed')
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
async def test_two_causes_each_log_a_traceback(caplog: pytest.LogCaptureFixture):
  a = FailingMarket(ConnectionError('socket a closed'))
  b = FailingMarket(ConnectionError('socket b closed'))
  gateway = FailingGateway({'a': a, 'b': b})
  ws = FakeWebSocket()

  await fail_streams(gateway, ws, ['a', 'b'] * 50)
  gateway._failures.close()

  assert len(tracebacks(caplog)) == 2
  assert sorted(r.message.split(' (')[0] for r in summaries(caplog)) == [
    '49 more streams failed with the same cause as [s0000000]',
    '49 more streams failed with the same cause as [s0000001]',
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
  failures = StreamFailureLog(server_log, max_bursts=4)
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
