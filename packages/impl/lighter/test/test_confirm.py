"""`place_order(..., confirm=...)` on Lighter: the acceptance is never final, so the
order is read back by client index (`accountOrders`) until it is no longer active.
Answered by stub endpoints: nothing reaches the network."""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from typing_extensions import Any, cast
from typed_lighter import Lighter
from typed_lighter.scaling import Scaler

from tribulnation.lighter.core import ClientIndexes, Shared
from tribulnation.lighter.market import markets
from tribulnation.lighter.market.markets import LighterPerpMarket
from tribulnation.sdk.market import Order, Settings

WAIT = timedelta(seconds=5)
"""A confirmation timeout far above the stubs' answers."""
ACCOUNT = 7
MARKET = 1
INDEX = 1764000000000001
SELL: Order = {'qty': '-0.5', 'price': '2500', 'type': 'LIMIT'}
IOC: Settings = {'lighter': {'time_in_force': 'immediate-or-cancel'}}
SHORT = timedelta(milliseconds=300)


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch):
  """Poll without the production backoff."""
  monkeypatch.setattr(markets, 'CONFIRM_FIRST', timedelta(0))
  monkeypatch.setattr(markets, 'CONFIRM_CAP', timedelta(milliseconds=10))


class FixedIndexes(ClientIndexes):
  """Always the same client order index."""

  def next(self) -> int:
    """The fixture index."""
    return INDEX


def row(status: str, *, filled: str, market: int = MARKET) -> dict[str, Any]:
  """An `accountOrders` row of the fixture order: a 0.5 sell IOC."""
  initial = Decimal('0.5')
  return {
    'order_index': 281476929600000,
    'client_order_index': INDEX,
    'order_id': '281476929600000',
    'client_order_id': str(INDEX),
    'market_index': market,
    'owner_account_index': ACCOUNT,
    'initial_base_amount': initial,
    'price': Decimal('2500.00'),
    'nonce': 1,
    'remaining_base_amount': initial - Decimal(filled),
    'is_ask': True,
    'base_size': 0,
    'base_price': 250000,
    'filled_base_amount': Decimal(filled),
    'filled_quote_amount': Decimal(filled) * 2500,
    'side': '',
    'type': 'limit',
    'time_in_force': 'immediate-or-cancel',
    'reduce_only': False,
    'trigger_price': Decimal('0.00'),
    'order_expiry': 0,
    'status': status,
    'trigger_status': 'na',
    'trigger_time': 0,
    'parent_order_index': 0,
    'parent_order_id': '0',
    'to_trigger_order_id_0': '0',
    'to_trigger_order_id_1': '0',
    'to_cancel_order_id_0': '0',
    'integrator_fee_collector_index': '0',
    'integrator_taker_fee': '0',
    'integrator_maker_fee': '0',
    'order_flags': 0,
    'order_version': 0,
    'block_height': 1,
    'timestamp': 1764000000,
    'created_at': 1764000000,
    'updated_at': 1764000000,
    'transaction_time': 1764000000000000,
  }


@dataclass
class Tx:
  """Accept every create-order transaction, as `sendTx` does."""

  requests: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

  async def create_order(
    self, request: dict[str, Any], *, price_protection: bool | None = None
  ) -> dict[str, Any]:
    """Record the request and accept it."""
    self.requests.append(request)
    return {
      'code': 200,
      'tx_hash': 'ab',
      'predicted_execution_time_ms': 1764000000005,
    }


@dataclass
class Orders:
  """`accountOrders` by client index, answering `answers` in turn, then the last."""

  answers: list[list[dict[str, Any]]]
  calls: list[tuple[list[int], int | None]] = field(
    default_factory=list[tuple[list[int], int | None]]
  )

  async def by_client_index(
    self, client_order_indexes: list[int], *, account_index: int | None = None
  ) -> dict[str, Any]:
    """The next answer's rows."""
    self.calls.append((client_order_indexes, account_index))
    rows = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
    return {'code': 200, 'orders': rows}


@dataclass
class Client:
  """The client attributes placing and confirming reach."""

  orders: Orders
  tx: Tx = field(default_factory=Tx)
  account_index: int | None = ACCOUNT
  account_signer: object | None = field(default_factory=object)
  """Any signer: trading checks one is configured."""

  @property
  def api(self) -> SimpleNamespace:
    """`api.account.orders`."""
    return SimpleNamespace(account=SimpleNamespace(orders=self.orders))


def market(*answers: list[dict[str, Any]]) -> tuple[LighterPerpMarket, Client]:
  """The fixture perp, whose `accountOrders` reads answer `answers` in turn."""
  client = Client(orders=Orders(list(answers)))
  shared = Shared(client=cast(Lighter, client), client_indexes=FixedIndexes())
  shared.scalers[MARKET] = Scaler(
    market_id=MARKET, symbol='ETH', price_decimals=2, size_decimals=4
  )
  return LighterPerpMarket(shared=shared, market_index=MARKET), client


async def test_unindexed_then_filled_reports_the_unsigned_fill():
  """Unknown while unexecuted or unindexed, then the final row: a sell's partial fill,
  unsigned."""
  m, client = market([], [], [row('canceled-not-enough-liquidity', filled='0.2')])

  response = await m.place_order(SELL, settings=IOC, confirm=WAIT)
  assert (response.id, response.filled_qty) == (str(INDEX), Decimal('0.2'))
  assert len(client.orders.calls) == 3
  assert client.orders.calls[0] == ([INDEX], ACCOUNT)


async def test_unfilled_ioc_confirms_zero():
  """An IOC that matched nothing is cancelled, not refused: it confirms `0`."""
  m, _ = market([row('canceled-not-enough-liquidity', filled='0')])

  response = await m.place_order(SELL, settings=IOC, confirm=WAIT)

  assert response.filled_qty == Decimal(0)


async def test_in_progress_is_polled():
  """An order still `in-progress` is active: reading goes on until it is done."""
  m, client = market([row('in-progress', filled='0')], [row('filled', filled='0.5')])

  response = await m.place_order(SELL, settings=IOC, confirm=WAIT)

  assert response.filled_qty == Decimal('0.5')
  assert len(client.orders.calls) == 2


async def test_other_market_row_is_not_this_order():
  """A row of the same client index on another market is not this order's state."""
  m, _ = market([row('filled', filled='0.5', market=MARKET + 1)])

  response = await m.place_order(SELL, settings=IOC, confirm=SHORT)

  assert response.filled_qty is None
  assert response.id == str(INDEX)


async def test_never_indexed_gives_no_fill():
  """An order never found within the timeout returns no fill, with its client
  index and the acceptance."""
  m, _ = market([])

  response = await m.place_order(SELL, settings=IOC, confirm=SHORT)

  assert response.filled_qty is None
  assert response.id == str(INDEX)
  assert response.details['tx_hash'] == 'ab'
