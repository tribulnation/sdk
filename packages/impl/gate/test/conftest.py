"""A Gate client without a network, listing invented markets."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_gate import Gate
from tribulnation.sdk.market import PerpMarket, SpotMarket
from tribulnation.gate import GateMarket

from .fakes import FUTURES, POSITION, Answers, Api, Fake


@pytest.fixture
def pair() -> dict[str, Any]:
  """What the package reads of a pair."""
  return {
    'id': 'BTC_USDT',
    'base': 'BTC',
    'quote': 'USDT',
    'precision': 1,
    'amount_precision': 6,
    'min_base_amount': Decimal('0.00001'),
    'min_quote_amount': Decimal(3),
    'max_quote_amount': Decimal(5000000),
    'trade_status': 'tradable',
  }


@pytest.fixture
def contract() -> dict[str, Any]:
  """What the package reads of a contract, here of 0.01 BTC."""
  return {
    'name': 'BTC_USDT',
    'quanto_multiplier': Decimal('0.01'),
    'order_price_round': Decimal('0.1'),
    'order_size_min': Decimal(1),
    'order_size_max': Decimal(1000),
    'enable_decimal': False,
    'leverage_min': Decimal(1),
    'leverage_max': Decimal(50),
    'order_price_deviate': Decimal('0.03'),
    'status': 'trading',
    'in_delisting': False,
    'index_price': Decimal(100),
    'mark_price': Decimal(101),
    'funding_rate': Decimal('0.0001'),
    'funding_next_apply': datetime(2026, 1, 1, 8, tzinfo=timezone.utc),
    'funding_interval': 28800,
    'position_size': Decimal(500),
  }


@pytest.fixture
def pairs(pair: dict[str, Any]) -> Answers:
  """The list of pairs."""
  return Answers([pair])


@pytest.fixture
def contracts(contract: dict[str, Any]) -> Answers:
  """The list of contracts."""
  return Answers([contract])


@pytest.fixture
def gone() -> Answers:
  """What Gate's list of all contracts has and the other does not: nothing."""
  return Answers([])


@pytest.fixture
def client(
  pairs: Answers, contracts: Answers, gone: Answers, monkeypatch: pytest.MonkeyPatch
) -> Gate:
  """A public client with those lists; tests replace the other methods they use."""
  client = Gate.new(public=True)
  monkeypatch.setattr(client.spot, 'currency_pairs', pairs)
  monkeypatch.setattr(client.futures, 'contracts', contracts)
  monkeypatch.setattr(client.futures, 'contracts_all', gone)
  return client


@pytest.fixture
def api(client: Gate, monkeypatch: pytest.MonkeyPatch) -> Api:
  """Replaces methods of the client by name. The futures account is a classic one in
  one-way mode, without positions."""

  def replace(name: str, fake: Fake) -> Fake:
    """Replace `name`, such as `spot.create_order`."""
    *path, method = name.split('.')
    target: Any = client
    for part in path:
      target = getattr(target, part)
    monkeypatch.setattr(target, method, fake)
    return fake

  replace('futures.accounts', Answers({'margin_mode': 0, 'position_mode': 'single'}))
  replace('futures.positions', Answers([]))
  return replace


@pytest.fixture
def venue(client: Gate) -> GateMarket:
  """The venue over the fake client."""
  return GateMarket(client=client)


@pytest.fixture
async def spot(venue: GateMarket) -> SpotMarket:
  """The pair."""
  return await venue.spot_market('spot:BTC_USDT')


@pytest.fixture
async def perp(venue: GateMarket) -> PerpMarket:
  """The contract."""
  return await venue.perp_market('perp:BTC_USDT')


@pytest.fixture
def futures(api: Api) -> Answers:
  """The futures account."""
  return api('futures.accounts', Answers(FUTURES))


@pytest.fixture
def positions(api: Api) -> Answers:
  """One short of 5 contracts, in cross margin."""
  return api('futures.positions', Answers([POSITION]))


@pytest.fixture
def spot_orders(api: Api) -> Answers:
  """Orders on pairs, which all rest."""
  answer: dict[str, Any] = {
    'id': '7',
    'status': 'open',
    'amount': Decimal(1),
    'left': Decimal(1),
  }
  return api('spot.create_order', Answers(answer))


@pytest.fixture
def perp_orders(api: Api) -> Answers:
  """Orders on contracts, which all rest."""
  answer: dict[str, Any] = {
    'id': 7,
    'status': 'open',
    'size': Decimal(5),
    'left': Decimal(5),
  }
  return api('futures.create_order', Answers(answer))
