"""A BTC-USDT market over a stand-in BingX client, so no test opens a connection, and a
clock that skips waits."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from typing_extensions import Any, AsyncIterator, Sequence, cast

import pytest
from typed_bingx import BingX
from typed_core.util import Stream, StreamManager

from tribulnation.bingx.core import Shared
from tribulnation.bingx.market.exchanges import BingXSpotExchange
from tribulnation.bingx.market.markets import BingXSpotMarket
from tribulnation.sdk.util import confirm

T0 = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)


def symbol_row(symbol: str, **overrides: Any) -> dict[str, Any]:
  """A row of the pair list: online, with a `0.01` tick and a `0.0001` step."""
  row: dict[str, Any] = {
    'symbol': symbol,
    'displayName': symbol,
    'status': 1,
    'apiStateBuy': True,
    'apiStateSell': True,
    'tickSize': Decimal('0.01'),
    'stepSize': Decimal('0.0001'),
    'minNotional': Decimal('0.5'),
  }
  return row | overrides


def order_row(id: int = 5, **overrides: Any) -> dict[str, Any]:
  """An order as BingX reports it: a resting sell."""
  row: dict[str, Any] = {
    'symbol': 'BTC-USDT',
    'orderId': id,
    'type': 'LIMIT',
    'side': 'SELL',
    'status': 'PENDING',
    'price': Decimal(50000),
    'origQty': Decimal('0.2'),
    'executedQty': Decimal(0),
  }
  return row | overrides


class Feed:
  """One channel of the fake client: counts its subscriptions and pushes messages."""

  def __init__(self):
    self.requests: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    """The arguments of each subscription."""
    self.closed = 0
    self.queue = asyncio.Queue[Any]()

  def __call__(self, *args: Any, **kwargs: Any) -> StreamManager[Any, Any, Any]:
    """The client's subscription; an exception pushed ends it."""

    async def messages() -> AsyncIterator[Any]:
      """What was pushed."""
      while True:
        message = await self.queue.get()
        if isinstance(message, Exception):
          raise message
        yield message

    async def unsubscribe():
      """Count the unsubscription."""
      self.closed += 1

    async def connect() -> Stream[Any, Any, Any]:
      """Count the subscription."""
      self.requests.append((args, kwargs))
      return Stream(None, messages(), unsubscribe)

    return StreamManager(connect)


class Fake:
  """The parts of the client the package calls. A test sets what each answers."""

  def __init__(self):
    self.market = SimpleNamespace(
      symbols=AsyncMock(return_value={'symbols': [symbol_row('BTC-USDT')]}),
      ticker=AsyncMock(return_value=[]),
      depth=AsyncMock(),
      klines=AsyncMock(return_value=[]),
    )
    self.trade = SimpleNamespace(
      place_order=AsyncMock(return_value=order_row()),
      cancel_order=AsyncMock(return_value=order_row()),
      cancel_all_orders=AsyncMock(return_value={'orders': None}),
      cancel_all_after=AsyncMock(),
      order_detail=AsyncMock(return_value=order_row()),
      open_orders=AsyncMock(return_value={'orders': []}),
      fills=AsyncMock(return_value={'fills': []}),
      commission_rate=AsyncMock(),
    )
    self.books = Feed()
    self.orders = Feed()
    self.spot_balance = AsyncMock(return_value={'balances': []})
    spot = SimpleNamespace(
      market=self.market,
      trade=self.trade,
      streams=SimpleNamespace(
        public=SimpleNamespace(depth=self.books),
        private=SimpleNamespace(orders=self.orders),
      ),
    )
    wallet = SimpleNamespace(spot_balance=self.spot_balance)
    self.shared = Shared(client=cast(BingX, SimpleNamespace(spot=spot, wallet=wallet)))
    self.exchange = BingXSpotExchange(shared=self.shared)
    self.btc = BingXSpotMarket(shared=self.shared, symbol='BTC-USDT')


@pytest.fixture
async def fake() -> Fake:
  """A fresh client, exchange and market."""
  return Fake()


class Clock:
  """A loop time that jumps to the next timer instead of waiting for it."""

  def __init__(self, loop: Any):
    self.now = 0.0
    select = loop._selector.select

    def skip(timeout: float | None = None) -> Sequence[Any]:
      """Pass the time the loop would sleep for."""
      self.now += timeout or 0
      return select(0)

    loop._selector.select = skip
    loop.time = lambda: self.now


@pytest.fixture
async def clock(fast_polls: None, monkeypatch: pytest.MonkeyPatch) -> Clock:
  """The running loop's time, skipping waits, with `confirm` polling at its real pace."""
  monkeypatch.setattr(confirm, 'FIRST_POLL', timedelta(milliseconds=100))
  monkeypatch.setattr(confirm, 'MAX_POLL', timedelta(seconds=1))
  return Clock(asyncio.get_running_loop())
