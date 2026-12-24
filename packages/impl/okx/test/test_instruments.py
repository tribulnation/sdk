"""Which instruments each exchange lists, their units and rules, and how long they last."""

import asyncio
from decimal import Decimal

import pytest
from typing_extensions import Any
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import PerpMarket, SpotMarket
from tribulnation.okx import OkxMarket

SWAP = 'BTC-USDT-SWAP'
XPERP = 'BTC-USD_UM_XPERP-310404'


async def test_each_exchange_lists_its_own(venue: OkxMarket, instruments: Any):
  """Swaps and X-Perps share `perp`."""
  assert await (await venue.spot_exchange('spot')).markets() == ['BTC-USDC']
  assert await (await venue.perp_exchange('perp')).markets() == [SWAP, XPERP]
  assert instruments.calls == ['SPOT', 'SWAP', 'FUTURES']


@pytest.mark.parametrize(
  ('fields', 'reason'),
  [
    ({'instType': 'SWAP', 'ctType': 'inverse'}, 'inverse'),
    ({'instType': 'FUTURES', 'ctType': 'inverse'}, 'inverse'),
    ({'instType': 'FUTURES', 'ruleType': 'normal'}, 'delivery date'),
    ({'instType': 'FUTURES', 'ruleType': 'pre_market'}, 'pre-market'),
    ({'instType': 'SWAP', 'ctVal': ''}, 'contract size'),
  ],
)
async def test_other_contracts_are_refused_with_the_reason(
  venue: OkxMarket, instruments: Any, fields: dict[str, Any], reason: str
):
  """They are not listed, and do not hide the ones that are."""
  row: dict[str, Any] = {'ctType': 'linear', 'ctVal': Decimal(1), 'ctMult': Decimal(1)}
  instruments.add(instId='OTHER', **(row | fields))
  exchange = await venue.perp_exchange('perp')
  assert await exchange.markets() == [SWAP, XPERP]
  with pytest.raises(ValueError, match=reason):
    await exchange.market('OTHER')


async def test_a_pre_market_swap_is_listed(venue: OkxMarket, instruments: Any):
  """Only X-Perps have to leave pre-market trading first."""
  instruments.add(
    instType='SWAP',
    ruleType='pre_market',
    instId='NEW-USDT-SWAP',
    ctType='linear',
    ctVal=Decimal(1),
    ctMult=Decimal(1),
  )
  exchange = await venue.perp_exchange('perp')
  assert 'NEW-USDT-SWAP' in await exchange.markets()


@pytest.mark.parametrize('exchange', ['spot', 'perp'])
async def test_unknown_id(venue: OkxMarket, exchange: str):
  """An ID that OKX does not list raises."""
  with pytest.raises(ValueError, match='Unknown OKX market: NOPE'):
    await (await venue.exchange(exchange)).market('NOPE')


async def test_contract_rules(swap: PerpMarket, xperp: PerpMarket):
  """Sizes in contracts become base units. The account chooses what X-Perps settle in."""
  rules = await swap.rules()
  assert (rules.tick_size, rules.step_size) == (Decimal('0.1'), Decimal('0.0001'))
  assert (rules.fixed_min_qty, rules.max_qty) == (Decimal('0.0001'), Decimal(10))
  assert (rules.fee_asset, rules.api) == ('USDT', True)
  rules = await xperp.rules()
  assert (rules.step_size, rules.fee_asset) == (Decimal('0.0001'), None)


async def test_the_multiplier_counts(venue: OkxMarket, instruments: Any):
  """A contract is `ctVal * ctMult` base units."""
  instruments.rows[1].update(ctMult=Decimal(10))
  market = await venue.perp_market(f'perp:{SWAP}')
  assert (await market.rules()).step_size == Decimal('0.001')


async def test_spot_rules(venue: OkxMarket, instruments: Any):
  """A pair's sizes are base units already, and its largest size can be unknown."""
  instruments.rows[0].update(maxLmtSz='', state='suspend')
  rules = await (await venue.spot_market('spot:BTC-USDC')).rules()
  assert (rules.base, rules.quote, rules.fee_asset) == ('BTC', 'USDC', None)
  assert (rules.step_size, rules.fixed_min_qty) == (
    Decimal('0.00000001'),
    Decimal('0.00001'),
  )
  assert (rules.max_qty, rules.api) == (None, False)


async def test_a_missing_tick_raises(venue: OkxMarket, instruments: Any):
  """It is never taken for zero, and only breaks its own market."""
  instruments.rows[1].update(tickSz='')
  await (await venue.perp_market(f'perp:{XPERP}')).rules()
  with pytest.raises(MissingData, match='tickSz') as caught:
    await (await venue.perp_market(f'perp:{SWAP}')).rules()
  assert (caught.value.market_id, caught.value.field) == (SWAP, 'tickSz')


async def test_the_rules_are_reused_for_an_hour(
  spot: SpotMarket, instruments: Any, monkeypatch: pytest.MonkeyPatch
):
  """Concurrent and later reads share one request, until it expires or on `refetch`."""
  await asyncio.gather(spot.rules(), spot.rules())
  assert instruments.calls == ['SPOT']
  await spot.rules(refetch=True)
  assert instruments.calls == ['SPOT'] * 2
  loop = asyncio.get_running_loop()
  now = loop.time()
  monkeypatch.setattr(loop, 'time', lambda: now + 3599)
  await spot.rules()
  assert instruments.calls == ['SPOT'] * 2
  monkeypatch.setattr(loop, 'time', lambda: now + 3601)
  await spot.rules()
  assert instruments.calls == ['SPOT'] * 3


async def test_a_market_sees_new_rules(swap: PerpMarket, instruments: Any):
  """An open market follows OKX's rules, and raises once it is delisted."""
  instruments.rows[1] = {**instruments.rows[1], 'tickSz': Decimal('0.5')}
  assert (await swap.rules()).tick_size == Decimal('0.1')
  assert (await swap.rules(refetch=True)).tick_size == Decimal('0.5')
  del instruments.rows[1]
  with pytest.raises(ValueError, match='Unknown OKX market'):
    await swap.rules(refetch=True)
