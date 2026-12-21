"""`place_order(..., confirm=...)`: the polling helper venues confirm with, and the
default `place_orders` (ADR 0083)."""

from typing_extensions import Any, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
import asyncio
import logging

import pytest

from tribulnation.sdk import NetworkError, OrderRejected
from tribulnation.sdk.impl.accounts import VenueId
from tribulnation.sdk.market import (
  Market,
  Order,
  OrderResponse,
  OrderState,
  Settings,
)
from tribulnation.sdk.market import _confirm
from tribulnation.sdk.market._confirm import wait_final

FAST = timedelta(milliseconds=60)
"""A timeout far above the polls' delays."""
SHORT = timedelta(milliseconds=20)
IOC: Order = {'type': 'MARKET', 'qty': Decimal('-2'), 'price': Decimal('100')}


@dataclass
class Reads:
  """An order read playing a script: each call takes the next entry (a final fill,
  `None` for not final yet, or an exception to raise); the last entry repeats."""

  script: list[Decimal | None | Exception]
  calls: int = 0

  async def __call__(self) -> Decimal | None:
    entry = self.script[min(self.calls, len(self.script) - 1)]
    self.calls += 1
    if isinstance(entry, Exception):
      raise entry
    return entry


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch):
  """Poll every few milliseconds, so several reads fit in a short timeout."""
  monkeypatch.setattr(_confirm, 'FIRST_POLL', timedelta(milliseconds=1))
  monkeypatch.setattr(_confirm, 'MAX_POLL', timedelta(milliseconds=4))


async def wait(reads: Reads, timeout: timedelta = FAST) -> Decimal | None:
  return await wait_final('order-1', reads, timeout)


async def test_a_final_read_answers_its_fill():
  reads = Reads([Decimal('2')])

  assert await wait(reads) == 2
  assert reads.calls == 1


async def test_a_final_zero_fill_is_an_answer():
  reads = Reads([Decimal('0')])

  assert await wait(reads) == 0
  assert reads.calls == 1


async def test_not_final_and_failed_reads_keep_polling():
  """`None` is not final (or venue lag), and a failed read, even a bug, is not an answer."""
  reads = Reads([None, NetworkError('reset'), KeyError('status'), Decimal('0.5')])

  assert await wait(reads) == Decimal('0.5')
  assert reads.calls == 4


@pytest.mark.parametrize('script', [[None], [NetworkError('down')]])
async def test_not_final_in_time_is_none(script: list[Decimal | None | Exception]):
  reads = Reads(script)

  assert await wait(reads, SHORT) is None
  assert reads.calls >= 2


async def test_only_the_last_failed_read_is_logged(caplog: pytest.LogCaptureFixture):
  reads = Reads([NetworkError('down')])

  with caplog.at_level(logging.WARNING, logger=_confirm.__name__):
    assert await wait(reads, SHORT) is None

  assert reads.calls >= 2
  assert [r.getMessage() for r in caplog.records] == [
    "Order order-1: confirmation read failed: NetworkError('down')"
  ]


async def test_the_wait_doubles_up_to_the_max_poll(monkeypatch: pytest.MonkeyPatch):
  delays: list[float] = []
  sleep = asyncio.sleep

  async def record(delay: float) -> None:
    delays.append(delay)
    await sleep(0)

  monkeypatch.setattr(asyncio, 'sleep', record)
  reads = Reads([None, None, None, None, Decimal('1')])

  assert await wait(reads, timedelta(seconds=10)) == 1
  assert delays == pytest.approx([0.001, 0.002, 0.004, 0.004, 0.004])


async def test_a_hanging_read_does_not_outlast_the_timeout():
  async def hang() -> Decimal | None:
    await asyncio.sleep(60)

  loop = asyncio.get_running_loop()
  start = loop.time()

  assert await wait_final('order-1', hang, SHORT) is None
  assert loop.time() - start < 1


class Stub(Market):
  """The abstract surface every fake leaves unimplemented."""

  @property
  def market_id(self) -> str:
    return 'BTC-USD'

  @property
  def exchange_id(self) -> str:
    return 'perp'

  @property
  def venue_id(self) -> VenueId:
    return 'hyperliquid'

  @property
  def account_id(self) -> str:
    return 'fake'

  async def depth(self, *, levels: int | None = None, settings: Any = {}) -> Any:
    raise NotImplementedError

  def depth_stream(self, **kwargs: Any) -> Any:
    raise NotImplementedError

  async def rules(self, *, refetch: bool = False) -> Any:
    raise NotImplementedError

  def candles(self, interval: Any, start: datetime, end: datetime) -> Any:
    raise NotImplementedError

  async def open_orders(self) -> Sequence[OrderState]:
    return []

  def trades_history(self, start: datetime, end: datetime) -> Any:
    raise NotImplementedError

  def trades_stream(self, **kwargs: Any) -> Any:
    raise NotImplementedError

  async def cancel_order(self, id: str, *, settings: Any = {}) -> Any:
    raise NotImplementedError


@dataclass(eq=False)
class FakeMarket(Stub):
  """A venue that keeps the default `place_orders`. Its `place_order` records each
  call's `confirm`, raises per order price from `refuse`, and answers `confirm` set
  with a fill of 2 once every order of the batch has been placed."""

  refuse: dict[Decimal, Exception] = field(default_factory=dict[Decimal, Exception])
  confirms: list[timedelta | None] = field(default_factory=list[timedelta | None])
  placed: int = 0
  batch: int = 1

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    self.confirms.append(confirm)
    if (error := self.refuse.get(Decimal(order['price']))) is not None:
      raise error
    self.placed += 1
    if confirm is None:
      return OrderResponse(id=str(self.placed))
    while self.placed < self.batch:
      await asyncio.sleep(0)
    return OrderResponse(id=str(self.placed), filled_qty=Decimal('2'))


REFUSED: Order = {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('99')}


async def test_place_orders_confirms_each_order_concurrently():
  """Each order is placed with `confirm`; one confirming does not hold up the next."""
  market = FakeMarket(refuse={Decimal('99'): OrderRejected('would cross')}, batch=2)

  first, second, third = await asyncio.wait_for(
    market.place_orders([IOC, REFUSED, IOC], confirm=FAST), 1
  )

  assert isinstance(first, OrderResponse) and first.filled_qty == 2
  assert isinstance(second, OrderRejected)
  assert isinstance(third, OrderResponse) and third.filled_qty == 2
  assert market.confirms == [FAST, FAST, FAST]


async def test_place_orders_without_confirm_passes_none():
  market = FakeMarket()

  results = await market.place_orders([IOC, IOC])

  assert [r.filled_qty for r in results if isinstance(r, OrderResponse)] == [None, None]
  assert market.confirms == [None, None]
