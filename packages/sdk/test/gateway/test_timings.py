"""Order timings: where each request's time went, per venue and operation."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from typing_extensions import Any
import asyncio
import gc
import logging
import re
import time
import weakref

from aiohttp import web
import pytest

from tribulnation.sdk import OrderRejected
from tribulnation.sdk.gateway import codec, timings
from tribulnation.sdk.gateway.proxy import ProxySDK
from tribulnation.sdk.gateway.server import gateway_app
from tribulnation.sdk.market import Order, OrderResponse

MARKET_ID = 'secret-account:perp:BTC'
ORDER: Order = {'type': 'POST_ONLY', 'qty': Decimal('7.31'), 'price': Decimal('64123')}


def busy(seconds: float):
  """Hold the event loop, as signing or parsing does."""
  end = time.perf_counter() + seconds
  while time.perf_counter() < end:
    pass


class FakeMarket:
  """Works 20 ms, waits 60 ms for its venue, works 10 ms."""

  venue_id = 'kucoin'
  cancelled: list[str] = []

  async def place_order(self, order: Order, **kwargs: Any) -> OrderResponse:
    """Answer, or refuse a zero price without calling the venue."""
    if not order['price']:
      busy(0.01)
      raise OrderRejected('price')
    busy(0.02)
    await asyncio.sleep(0)
    await asyncio.sleep(0.06)
    busy(0.01)
    return OrderResponse(id='venue-order-id', filled_qty=None)

  async def cancel_order(self, id: str, **kwargs: Any) -> str:
    """Never answered; notes that it was cancelled."""
    try:
      await asyncio.Event().wait()
    except asyncio.CancelledError:
      self.cancelled.append(id)
      raise
    return id


class FakeSDK:
  """An SDK whose every market is a `FakeMarket`."""

  async def __aenter__(self):
    return self

  async def __aexit__(self, *exc: object):
    pass

  async def market(self, id: str) -> FakeMarket:
    """The fake market."""
    return FakeMarket()


@asynccontextmanager
async def gateway(path: Path) -> AsyncIterator[ProxySDK]:
  """A client of a gateway serving `FakeSDK`, which stops when the body ends."""
  runner = web.AppRunner(gateway_app(FakeSDK()), shutdown_timeout=1.0)  # type: ignore[arg-type]
  await runner.setup()
  await web.UnixSite(runner, str(path / 'gateway.sock')).start()
  try:
    async with ProxySDK.at(f'unix://{path / "gateway.sock"}') as sdk:
      yield sdk
  finally:
    await runner.cleanup()


async def place(sdk: ProxySDK, order: Order):
  """Place `order` without resolving the market first."""
  return await sdk._conn.call(
    codec.PlaceOrderReq(id='1', market_id=MARKET_ID, order=order)
  )


def part(line: str, name: str) -> float:
  """Milliseconds of `name` in a `slowest` line."""
  found = re.search(rf'{name}=([\d.]+)ms', line)
  assert found is not None
  return float(found[1])


@pytest.mark.asyncio
async def test_time_is_split_between_the_gateway_and_the_venue(
  tmp_path: Path, caplog: pytest.LogCaptureFixture
):
  caplog.set_level(logging.INFO, timings.log.name)
  async with gateway(tmp_path) as sdk:
    await place(sdk, ORDER)
  summary, slowest = caplog.messages
  assert summary.startswith('kucoin place_order POST_ONLY n=1 failed=0 | queue p50=')
  assert re.match(
    r'kucoin place_order POST_ONLY slowest: \d{4}-\d\d-\d\dT[\d:.]+Z perp:BTC ', slowest
  )
  assert part(slowest, 'out') >= 20
  assert part(slowest, 'venue') >= 59
  assert part(slowest, 'back') >= 10
  parts = sum(part(slowest, p) for p in ('queue', 'out', 'venue', 'back'))
  assert parts == pytest.approx(part(slowest, 'total'), abs=0.05)


@pytest.mark.asyncio
async def test_failures_are_counted_and_nothing_private_is_logged(
  tmp_path: Path, caplog: pytest.LogCaptureFixture
):
  caplog.set_level(logging.INFO, timings.log.name)
  async with gateway(tmp_path) as sdk:
    await place(sdk, ORDER)
    with pytest.raises(OrderRejected):
      await place(sdk, {**ORDER, 'price': Decimal(0)})
  assert 'n=2 failed=1' in caplog.messages[0]
  for private in ('secret-account', '7.31', '64123', 'venue-order-id'):
    assert private not in caplog.text


@pytest.mark.asyncio
async def test_a_client_leaving_still_cancels_its_calls(
  tmp_path: Path, caplog: pytest.LogCaptureFixture
):
  caplog.set_level(logging.INFO, timings.log.name)
  async with gateway(tmp_path) as sdk:
    cancel = codec.CancelOrderReq(id='1', market_id=MARKET_ID, order_id='1')
    with pytest.raises(asyncio.TimeoutError):
      await asyncio.wait_for(sdk._conn.call(cancel), 0.1)
  assert FakeMarket.cancelled == ['1']
  assert not caplog.messages


@pytest.mark.asyncio
async def test_nothing_is_timed_unless_the_logger_is_on(
  tmp_path: Path, caplog: pytest.LogCaptureFixture
):
  async with gateway(tmp_path) as sdk:
    await place(sdk, ORDER)
  assert not caplog.messages


@pytest.mark.asyncio
async def test_a_summary_is_logged_every_interval(
  tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
):
  caplog.set_level(logging.INFO, timings.log.name)
  monkeypatch.setattr(timings, 'INTERVAL', 0.02)
  async with gateway(tmp_path) as sdk:
    await place(sdk, ORDER)
    await asyncio.sleep(0.1)
    assert len(caplog.messages) == 2


def timing(at: float, *, out: float, venue: float) -> timings.Timing:
  """A request received at `at`, with no `queue` or `back`."""
  t = timings.Timing(at)
  t.started, t.sent, t.answered = at, at + out, at + out + venue
  t.replied, t.market = t.answered, 'perp:BTC'
  return t


def test_quantiles_and_the_slowest_requests(caplog: pytest.LogCaptureFixture):
  caplog.set_level(logging.INFO, timings.log.name)
  window = [timing(i, out=0.001, venue=i / 1000) for i in range(1, 100)]
  window.append(timing(100, out=0.05, venue=0.01))
  orders = timings.OrderTimings()
  orders.window['kucoin', 'cancel_order'] = window
  orders.report()
  summary, slowest, slowest_here = caplog.messages
  assert 'n=100 failed=0' in summary
  assert 'venue p50=49.00ms p90=89.00ms p99=98.00ms max=99.00ms' in summary
  assert slowest.startswith('kucoin cancel_order slowest: ')
  assert part(slowest, 'venue') == 99
  assert slowest_here.startswith('kucoin cancel_order slowest here: ')
  assert part(slowest_here, 'out') == 50


def test_operations_are_told_apart():
  place = codec.PlaceOrderReq(id='1', market_id=MARKET_ID, order=ORDER, confirm=1.0)
  cancel = codec.CancelOrderReq(id='1', market_id=MARKET_ID, order_id='1')
  assert timings.operation(place) == 'place_order POST_ONLY confirm'
  assert timings.operation(cancel) == 'cancel_order'


def test_a_market_is_named_without_its_account():
  assert timings.public_market('secret:perp.1:BTC-USD') == 'perp:BTC-USD'
  assert timings.public_market('secret:perp:xyz:GOLD') == 'perp:xyz:GOLD'


@pytest.mark.asyncio
async def test_a_call_that_never_waits_has_no_venue_part(
  tmp_path: Path, caplog: pytest.LogCaptureFixture
):
  caplog.set_level(logging.INFO, timings.log.name)
  async with gateway(tmp_path) as sdk:
    with pytest.raises(OrderRejected):
      await place(sdk, {**ORDER, 'price': Decimal(0)})
  assert part(caplog.messages[1], 'venue') == 0
  assert part(caplog.messages[1], 'out') >= 10


@pytest.mark.asyncio
async def test_a_market_that_fails_to_load_is_counted(
  tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
):
  async def market(self: FakeSDK, id: str) -> FakeMarket:
    """Fail to load."""
    raise ValueError('down')

  monkeypatch.setattr(FakeSDK, 'market', market)
  caplog.set_level(logging.INFO, timings.log.name)
  async with gateway(tmp_path) as sdk:
    with pytest.raises(Exception, match='down'):
      await place(sdk, ORDER)
  assert caplog.messages[0].startswith('unresolved place_order POST_ONLY n=1 failed=1')


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel', [False, True])
async def test_a_failed_call_is_freed_at_once(cancel: bool):
  freed: list[weakref.ref[FakeMarket]] = []
  answer = asyncio.get_running_loop().create_future()

  async def call():
    """Wait for an answer that never comes, holding a market."""
    market = FakeMarket()
    freed.append(weakref.ref(market))
    await answer

  async def run():
    """Time the call."""
    await timings.Watched(call(), timings.Timing(0))

  gc.disable()
  try:
    task = asyncio.create_task(run())
    await asyncio.sleep(0)
    if cancel:
      task.cancel()
    else:
      answer.set_exception(ValueError('refused'))
    await asyncio.wait([task])
    assert task.cancelled() if cancel else isinstance(task.exception(), ValueError)
    del task, answer
    await asyncio.sleep(0)
    assert freed[0]() is None
  finally:
    gc.enable()
