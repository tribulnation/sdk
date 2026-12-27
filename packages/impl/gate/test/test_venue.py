"""Credentials, IDs, the lists of markets and their rules."""

from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_gate import Gate
from tribulnation.sdk.core import AuthError
from tribulnation.sdk.market import PerpMarket, SpotMarket
from tribulnation.gate import GateMarket

from .fakes import Answers


def test_credentials(monkeypatch: pytest.MonkeyPatch):
  """A private venue takes them from the environment and raises without; a public one
  needs none."""
  monkeypatch.setenv('GATE_API_KEY', 'invented')
  monkeypatch.setenv('GATE_API_SECRET', 'invented')
  GateMarket.new()
  monkeypatch.delenv('GATE_API_SECRET')
  with pytest.raises(AuthError):
    GateMarket.new()
  GateMarket.new(public=True)


def test_ids():
  """The testnet is a venue of its own, and the account key defaults to the venue."""
  assert GateMarket.new(public=True).account_id == 'gate'
  assert GateMarket.new(public=True, testnet=True).account_id == 'gate_testnet'
  venue = GateMarket.new(public=True, account_id='mine')
  assert (venue.account_id, venue.venue_id) == ('mine', 'gate')


async def test_every_part_keeps_the_venue(client: Gate):
  """Down to each market. A pair and a contract of the same name stay apart."""
  venue = GateMarket(client=client, testnet=True)
  for id in ('spot:BTC_USDT', 'perp:BTC_USDT'):
    market = await venue.market(id)
    assert (market.venue_id, market.id) == ('gate_testnet', f'gate_testnet:{id}')
  assert [e['id'] for e in await venue.exchanges()] == ['spot', 'perp']
  with pytest.raises(ValueError):
    await venue.exchange('margin')


@pytest.mark.parametrize('exchange_id', ['spot', 'perp'])
async def test_markets(
  venue: GateMarket, pairs: Answers, contracts: Answers, exchange_id: str
):
  """One request lists them all, and is reused; an unknown one is refused."""
  exchange = await venue.exchange(exchange_id)
  assert await exchange.markets() == ['BTC_USDT']
  await exchange.market('BTC_USDT')
  with pytest.raises(ValueError, match='NOPE'):
    await exchange.market('NOPE')
  assert len(pairs.calls) + len(contracts.calls) == 1


async def test_only_usdt_contracts(venue: GateMarket, contracts: Answers):
  """Those settled in BTC are not asked for: their size is not an amount of coins."""
  await (await venue.exchange('perp')).markets()
  assert contracts.calls == [{'args': ('usdt',)}]


async def test_spot_rules(spot: SpotMarket, pair: dict[str, Any], pairs: Answers):
  """Steps come from Gate's numbers of decimals."""
  rules = await spot.rules()
  assert (rules.base, rules.quote, rules.fee_asset) == ('BTC', 'USDT', None)
  assert (rules.tick_size, rules.step_size) == (Decimal('0.1'), Decimal('0.000001'))
  assert (rules.fixed_min_qty, rules.min_value) == (Decimal('0.00001'), 3)
  assert (rules.max_qty, rules.fees, rules.api) == (None, None, True)
  pairs.rows = [{**pair, 'trade_status': 'sellable'}]
  assert (await spot.rules()).api
  assert not (await spot.rules(refetch=True)).api
  pairs.rows = []
  with pytest.raises(ValueError, match='BTC_USDT'):
    await spot.rules(refetch=True)


async def test_perp_rules(
  perp: PerpMarket, contract: dict[str, Any], contracts: Answers
):
  """In BTC, not in contracts of 0.01 BTC."""
  rules = await perp.rules()
  assert (rules.fee_asset, rules.fees, rules.api) == ('USDT', None, True)
  assert (rules.tick_size, rules.step_size) == (Decimal('0.1'), Decimal('0.01'))
  assert (rules.fixed_min_qty, rules.max_qty) == (Decimal('0.01'), 10)
  assert (rules.rel_min_price, rules.rel_max_price) == (
    Decimal('0.97'),
    Decimal('1.03'),
  )
  changed: dict[str, Any] = {
    'enable_decimal': True,
    'order_size_min': Decimal('0.1'),
    'in_delisting': True,
  }
  contracts.rows = [{**contract, **changed}]
  rules = await perp.rules(refetch=True)
  assert (rules.step_size, rules.api) == (Decimal('0.001'), False)
  contracts.rows = []
  with pytest.raises(ValueError, match='BTC_USDT'):
    await perp.rules(refetch=True)


async def test_a_contract_that_is_closing(
  venue: GateMarket,
  perp: PerpMarket,
  contract: dict[str, Any],
  contracts: Answers,
  gone: Answers,
):
  """Gate moves it to the list of all contracts. It still opens, but is not listed."""
  contracts.rows = []
  gone.rows = [{**contract, 'status': 'delisting', 'in_delisting': True}]
  assert not (await perp.rules(refetch=True)).api
  exchange = await venue.perp_exchange('perp')
  assert await exchange.markets() == []
  market = await exchange.market('BTC_USDT')
  assert (await market.rules()).step_size == Decimal('0.01')
  assert gone.calls == [{'args': ('usdt',)}]


async def test_a_contract_without_a_size(venue: GateMarket, contract: dict[str, Any]):
  """Its sizes would all be 0."""
  contract['quanto_multiplier'] = Decimal(0)
  with pytest.raises(ValueError, match='no size in the base asset'):
    await venue.perp_market('perp:BTC_USDT')
