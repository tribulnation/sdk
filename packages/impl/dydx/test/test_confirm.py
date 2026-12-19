"""`place_order(..., confirm=...)` on dYdX: a short-term order is final when the indexer
reports it `FILLED` or has indexed a block past its `good_til_block`; a stateful one is
final once its `GET /v4/orders/{id}` row is `FILLED` or `CANCELED`. Answered by stub
endpoints: nothing reaches the network."""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing_extensions import Any, cast
from unittest.mock import AsyncMock

import pytest
from typed_core import exceptions as core
from typed_dydx.indexer.schemas import PerpetualMarket
from typed_dydx.node.orders.place_order import PlacedOrder
from typed_dydx.protos.cosmos.tx.v1beta1 import BroadcastTxResponse
from typed_dydx.protos.dydxprotocol import clob, subaccounts

from tribulnation.dydx.market.impl.mixin import Shared
from tribulnation.dydx.market.impl.orders import (
  indexer_order_id,
  indexer_subaccount_id,
  serialize_id,
)
from tribulnation.dydx.market import market as market_module
from tribulnation.dydx.market.market import Market
from tribulnation.sdk.market import Order, OrderResponse, Settings
from tribulnation.sdk.market._confirm import wait_final

WAIT = timedelta(seconds=5)
"""A confirmation timeout far above the stubs' answers."""
ADDRESS = 'dydx1039f5sxkl0t39vxcsnmlu62ly22typdap0zkyn'
OTHER = 'dydx1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq'
MARKET = cast(PerpetualMarket, {'ticker': 'BTC-USD', 'clobPairId': 0})
GTB = 1_003
SELL: Order = {'type': 'LIMIT', 'qty': Decimal('-0.002'), 'price': Decimal('60000')}
IOC: Settings = {
  'dydx': {
    'flags': 'SHORT_TERM',
    'tif': 'IMMEDIATE_OR_CANCEL',
    'good_til_block': GTB,
  }
}
SHORT = timedelta(milliseconds=300)


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch):
  """Poll without the production backoff."""

  def fast(id: str, read: Any, timeout: timedelta, **_: Any) -> Any:
    return wait_final(
      id, read, timeout, first=timedelta(0), cap=timedelta(milliseconds=10)
    )

  monkeypatch.setattr(market_module, 'wait_final', fast)


def order_id(*, flags: int = 0, number: int = 0, owner: str = ADDRESS) -> clob.OrderId:
  """The protocol id of the fixture BTC-USD order (client id 7)."""
  return clob.OrderId(
    client_id=7,
    order_flags=flags,
    clob_pair_id=0,
    subaccount_id=subaccounts.SubaccountId(owner=owner, number=number),
  )


def row(status: str, *, filled: str, flags: int = 0) -> dict[str, Any]:
  """The indexer's `GET /v4/orders/{id}` row of the fixture order: a 0.002 sell."""
  return {
    'id': indexer_order_id(order_id(flags=flags)),
    'subaccountId': indexer_subaccount_id(ADDRESS, 0),
    'clientId': 7,
    'clobPairId': 0,
    'side': 'SELL',
    'size': Decimal('0.002'),
    'totalFilled': Decimal(filled),
    'price': Decimal('60000'),
    'type': 'LIMIT',
    'status': status,
    'timeInForce': 'IOC',
    'reduceOnly': False,
    'orderFlags': flags,
    'goodTilBlock': GTB if flags == 0 else None,
    'postOnly': False,
    'ticker': 'BTC-USD',
  }


NOT_FOUND = core.BadRequest(404, {'errors': [{'msg': 'No order found'}]})
"""What the indexer raises for an order it has no row for."""


@dataclass
class Indexer:
  """The indexer's `get_order` and `get_height`, answering scripts in turn, then the
  last item; an exception in a script is response."""

  orders: list[Any]
  heights: list[int] = field(default_factory=lambda: [GTB - 2])
  read: list[str] = field(default_factory=list[str])
  """The indexer ids of the orders read, in turn."""
  height_reads: int = 0

  @property
  def order_reads(self) -> int:
    """How many order reads there were."""
    return len(self.read)

  @staticmethod
  def next(script: list[Any]) -> Any:
    """The script's next answer, raised if it is an exception."""
    answer = script.pop(0) if len(script) > 1 else script[0]
    if isinstance(answer, Exception):
      raise answer
    return answer

  async def get_order(self, order_id: str) -> Any:
    """The next order answer."""
    self.read.append(order_id)
    return self.next(self.orders)

  async def get_height(self) -> Any:
    """The next height."""
    self.height_reads += 1
    return {'height': self.next(self.heights), 'time': '2026-12-01T00:00:00.000Z'}


def market(
  indexer: Indexer, *, flags: int = 0, gtb: int | None = GTB, subaccount: int = 0
) -> Market:
  """The BTC-USD market of subaccount `subaccount`, whose node accepts every order as
  the fixture order and whose indexer is `indexer`."""
  placed = PlacedOrder(
    tx=BroadcastTxResponse(),
    order=clob.Order(
      order_id=order_id(flags=flags),
      side=clob.OrderSide.SELL,
      quantums=20_000_000,
      subticks=6_000_000_000,
      good_til_block=gtb,
      good_til_block_time=None if gtb is not None else 1_790_000_000,
    ),
  )
  shared = SimpleNamespace(
    client=SimpleNamespace(
      node=SimpleNamespace(place_order=AsyncMock(return_value=placed)),
      indexer=SimpleNamespace(data=indexer),
    ),
    require_address=lambda: ADDRESS,
    parent_subaccount=0,
  )
  return Market(
    shared=cast(Shared, shared), perpetual_market=MARKET, subaccount=subaccount
  )


async def test_filled_returns_without_waiting_for_expiry():
  """`FILLED` is consensus and complete: no need to wait for the expiry block."""
  indexer = Indexer([NOT_FOUND, row('FILLED', filled='0.002')])
  m = market(indexer)

  response = await m.place_order(SELL, settings=IOC, confirm=WAIT)
  assert response.filled_qty == Decimal('0.002')
  assert response.id == serialize_id(order_id())
  assert set(indexer.read) == {indexer_order_id(order_id())}


async def test_earlier_order_with_the_same_id_is_not_this_one():
  """An earlier order that reused the random client id shares the indexer id; its
  `FILLED` row, with its own `goodTilBlock`, is not this order's fill."""
  earlier: dict[str, Any] = {**row('FILLED', filled='0.002'), 'goodTilBlock': GTB - 500}
  indexer = Indexer([earlier], heights=[GTB, GTB + 1])

  response = await market(indexer).place_order(SELL, settings=IOC, confirm=WAIT)

  assert response.filled_qty == Decimal(0)
  assert indexer.height_reads == 2


async def test_unfilled_ioc_is_zero_once_past_its_expiry():
  """An IOC that matched nothing has no indexer row: once the indexer is past its
  `good_til_block`, it filled nothing."""
  indexer = Indexer([NOT_FOUND], heights=[GTB - 1, GTB, GTB + 1])
  m = market(indexer)

  response = await m.place_order(SELL, settings=IOC, confirm=WAIT)

  assert response.filled_qty == Decimal(0)
  assert indexer.height_reads == 3


async def test_best_effort_cancel_waits_for_expiry():
  """`BEST_EFFORT_CANCELED` is one node's view: the partial fill is final only past the
  expiry block, read again after that height."""
  indexer = Indexer(
    [
      row('BEST_EFFORT_CANCELED', filled='0.001'),
      row('BEST_EFFORT_CANCELED', filled='0.001'),
      row('BEST_EFFORT_CANCELED', filled='0.0015'),
    ],
    heights=[GTB, GTB + 1],
  )
  m = market(indexer)

  response = await m.place_order(SELL, settings=IOC, confirm=WAIT)

  assert response.filled_qty == Decimal('0.0015')
  assert indexer.order_reads == 3


async def test_unvalidated_string_heights_are_compared_as_numbers():
  """Without validation the indexer's heights and `goodTilBlock` are strings."""
  raw: dict[str, Any] = {
    **row('BEST_EFFORT_CANCELED', filled='0.001'),
    'goodTilBlock': str(GTB),
  }
  indexer = Indexer([raw], heights=cast(list[int], [str(GTB + 1)]))

  response = await market(indexer).place_order(SELL, settings=IOC, confirm=WAIT)

  assert response.filled_qty == Decimal('0.001')


async def test_expiry_never_reached_gives_no_fill():
  """An indexer still short of the expiry block at the timeout: no fill."""
  indexer = Indexer([NOT_FOUND], heights=[GTB])
  m = market(indexer)

  response = await m.place_order(SELL, settings=IOC, confirm=SHORT)

  assert response.filled_qty is None
  assert response.id == serialize_id(order_id())


async def test_read_errors_are_retried():
  """A rate-limited read is retried."""
  limited = core.RateLimited(429, {'errors': []})
  indexer = Indexer([limited, row('FILLED', filled='0.002')])

  response = await market(indexer).place_order(SELL, settings=IOC, confirm=WAIT)

  assert response.filled_qty == Decimal('0.002')
  assert indexer.order_reads == 2


async def test_a_failed_last_read_gives_no_fill(monkeypatch: pytest.MonkeyPatch):
  """A read error at the timeout leaves the fill unknown. With no time left there is
  one read, which gets a whole poll cap (production timing), so it is not timed out."""
  monkeypatch.setattr(market_module, 'wait_final', wait_final)
  indexer = Indexer([core.RateLimited(429, {'errors': []})])

  response = await market(indexer).place_order(SELL, settings=IOC, confirm=timedelta(0))

  assert response.filled_qty is None
  assert indexer.order_reads == 1


async def test_stateful_order_is_final_once_canceled_by_consensus():
  """A long-term order has no block expiry: its row is polled until `FILLED` or
  `CANCELED`; `BEST_EFFORT_CANCELED` is one node's view and can still fill."""
  long_term = 64
  indexer = Indexer(
    [
      NOT_FOUND,
      row('BEST_EFFORT_OPENED', filled='0', flags=long_term),
      row('BEST_EFFORT_CANCELED', filled='0', flags=long_term),
      row('CANCELED', filled='0.001', flags=long_term),
    ]
  )
  m = market(indexer, flags=long_term, gtb=None)

  response = await m.place_order(SELL, confirm=WAIT)

  assert response.filled_qty == Decimal('0.001')
  assert indexer.height_reads == 0


async def test_place_orders_confirms_each():
  """`place_orders` confirms each placed order the same way."""
  indexer = Indexer([row('FILLED', filled='0.002')])

  (result,) = await market(indexer).place_orders([SELL], settings=IOC, confirm=WAIT)
  assert isinstance(result, OrderResponse) and result.filled_qty == Decimal('0.002')


async def test_query_order_reads_the_order_by_indexer_id():
  """`query_order` reads one row, signed and with this market's SDK id."""
  indexer = Indexer([row('BEST_EFFORT_CANCELED', filled='0.001')])
  m = market(indexer)

  state = await m.query_order(serialize_id(order_id()))

  assert state is not None
  assert (state.id, state.filled_qty, state.active) == (
    serialize_id(order_id()),
    Decimal('-0.001'),
    False,
  )


async def test_query_order_unknown_is_none():
  """A 404 is `None`, not an error, and so is a malformed id."""
  m = market(Indexer([NOT_FOUND]))

  assert await m.query_order(serialize_id(order_id())) is None
  assert await m.query_order('not-an-id') is None


async def test_query_order_skips_other_accounts():
  """Another owner's, or from a child market another child's, order is not read."""
  indexer = Indexer([row('FILLED', filled='0.002')])

  assert await market(indexer).query_order(serialize_id(order_id(owner=OTHER))) is None
  child = market(indexer, subaccount=128)
  assert await child.query_order(serialize_id(order_id(number=256))) is None
  assert indexer.order_reads == 0


async def test_query_order_parent_sees_children():
  """The parent's market reads its children's orders, as `list_parent_orders` did."""
  indexer = Indexer([row('FILLED', filled='0.002')])

  state = await market(indexer).query_order(serialize_id(order_id(number=128)))

  assert state is not None and state.filled_qty == Decimal('-0.002')
