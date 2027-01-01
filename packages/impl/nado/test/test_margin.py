"""What an order can have on a perpetual and on spot, from one snapshot."""

from collections import Counter
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from typing_extensions import Any

from tribulnation.nado.core import Shared
from tribulnation.nado.market.markets import NadoPerpMarket, NadoSpotMarket
from tribulnation.sdk.core import NotSupported

from .conftest import SENDER, X18, symbol

MINUTE = timedelta(minutes=1)
D = Decimal


def raw(value: str | int | Decimal) -> int:
  """A venue integer."""
  return int(D(value) * X18)


def product(id: int, *, price: str, weight: str, **overrides: Any) -> dict[str, Any]:
  """A product row: its weights as far below as above 1, 1000 of it open."""
  row: dict[str, Any] = {
    'product_id': id,
    'oracle_price_x18': raw(price),
    'risk': {
      'long_weight_initial_x18': raw(weight),
      'short_weight_initial_x18': raw(2 - D(weight)),
      'price_x18': raw(price),
    },
    'state': {'open_interest': raw(1000)},
  }
  return row | overrides


def serve(
  fake: Any,
  *,
  health: str = '100',
  usdt0: str = '500',
  kbtc: str = '0',
  btc: str = '0',
  isolated: int | None = None,
  mark: str = '100',
  oracle: str = '100',
) -> Counter[str]:
  """Answer every read `margin` makes, counting the requests: BTC-PERP and ETH-PERP open at
  10x, and KBTC counts for 80%."""
  calls = Counter[str]()
  perps = [product(i, price=oracle, weight='0.9') for i in (2, 4)]
  spots = [product(0, price='1', weight='1'), product(1, price='100', weight='0.8')]

  async def subaccount_info(*, subaccount: str) -> Any:
    calls['subaccount_info'] += 1
    assert subaccount == SENDER
    rows: dict[str, Any] = {
      'healths': [{'health': raw(h)} for h in (health, '550', '1000')],
      'spot_balances': [
        {'product_id': 0, 'balance': {'amount': raw(usdt0)}},
        {'product_id': 1, 'balance': {'amount': raw(kbtc)}},
      ],
      'perp_balances': [{'product_id': 2, 'balance': {'amount': raw(btc)}}],
      'spot_products': spots,
      'perp_products': perps,
    }
    return rows

  async def isolated_positions(subaccount: str) -> Any:
    calls['isolated_positions'] += 1
    rows: list[Any] = [
      {'base_balance': {'product_id': isolated, 'balance': {'amount': X18}}}
    ]
    return {'isolated_positions': rows if isolated is not None else []}

  async def all_products() -> Any:
    calls['all_products'] += 1
    rows: dict[str, Any] = {'spot_products': spots, 'perp_products': perps}
    return rows

  async def perp_prices(ids: list[int]) -> Any:
    calls['perp_prices'] += 1
    return {str(i): {'mark_price_x18': raw(mark)} for i in ids}

  async def positions(sender: str, *, product_id: int, **kwargs: Any) -> Any:
    calls['positions'] += 1
    row: dict[str, Any] = {
      'product_id': product_id,
      'direction': D(btc) > 0,
      'amount': abs(raw(btc)),
      'average_entry_price': raw(90),
    }
    return {'positions': [row]}

  fake.gateway.subaccount_info = subaccount_info
  fake.gateway.isolated_positions = isolated_positions
  fake.gateway.all_products = all_products
  fake.archive.perp_prices = perp_prices
  fake.archive.positions = positions
  return calls


@pytest.fixture(autouse=True)
def listing(shared: Shared, fake: Any):
  """Nado lists the products that `shared` has cached."""

  async def symbols() -> Any:
    return {'symbols': dict(shared.symbols)}

  fake.gateway.symbols = symbols


def perp(shared: Shared, name: str = 'BTC-PERP', id: int = 2) -> NadoPerpMarket:
  """A perpetual over `shared`."""
  return NadoPerpMarket(shared=shared, symbol=name, product_id=id)


def spot(shared: Shared) -> NadoSpotMarket:
  """KBTC over `shared`."""
  return NadoSpotMarket(shared=shared, symbol='KBTC', product_id=1)


def cap(shared: Shared, notional: int):
  """Cap both perpetuals' open interest."""
  for name, id in (('BTC-PERP', 2), ('ETH-PERP', 4)):
    shared.symbols[name] = symbol(name, id, max_open_interest_x18=notional * X18)


async def test_opening_a_perpetual(shared: Shared, fake: Any):
  """The initial health at 10x over the oracle price, plus what a price beyond it loses."""
  serve(fake)
  margin = await perp(shared).margin()
  assert (margin.mark, margin.leverage, margin.counted_position) == (100, 10, 0)
  assert margin.available_qty('buy', D(100), D(0)) == 10
  assert margin.available_qty('sell', D(100), D(0)) == 10
  assert margin.available_qty('buy', D(50), D(0)) == 10
  assert margin.available_qty('sell', D(90), D(0)) == 5
  assert margin.hold(D(-5), D(90), D(0)).amount == 100
  assert margin.funding.collateral_id == 'nado:spot:USDT0'
  assert margin.maintenance_ratio == D('0.45')


async def test_closing_and_turning_around(shared: Shared, fake: Any):
  """Closing needs no health. Nado does not say that one order can turn a position around,
  so none does, whatever the health."""
  serve(fake, btc='3')
  margin = await perp(shared).margin()
  assert margin.counted_position == 3
  assert margin.available_qty('sell', D(100), D(3)) == 3
  assert margin.available_qty('sell', D(100), D(4)) == 4
  assert margin.available_qty('buy', D(100), D(3)) == 10
  serve(fake, btc='3', health='-5')
  margin = await perp(shared).margin()
  assert margin.available_qty('sell', D(100), D(3)) == 3
  assert margin.available_qty('buy', D(100), D(3)) == 0


@pytest.mark.parametrize(
  'mark,oracle,qty', [('100', '100', '4'), ('125', '100', '4'), ('80', '100', '3.2')]
)
async def test_the_cap_keeps_its_quantity_at_the_oracle_price(
  shared: Shared, fake: Any, mark: str, oracle: str, qty: str
):
  """Room for 4 at the mark is never more at the oracle price; the public limit stays at the
  mark."""
  serve(fake, mark=mark, oracle=oracle, btc='3')
  room = 4 * int(mark)
  cap(shared, 1000 * int(mark) + room)
  margin = await perp(shared).margin()
  assert margin.available_qty('buy', D(oracle), D(3)) == D(qty)
  assert margin.available_qty('sell', D(oracle), D(3)) == 3
  assert margin.limits.short == margin.limits.long
  assert (await perp(shared).remaining_position_limit()).long == room


async def test_perpetuals_need_an_account_with_only_usdt0(shared: Shared, fake: Any):
  """A spot asset held or owed may hedge the perpetual; owed USDT0 is just less health."""
  for kbtc in ('0.1', '-0.1'):
    serve(fake, kbtc=kbtc)
    with pytest.raises(NotSupported, match='only USDT0'):
      await perp(shared).margin()
  serve(fake, usdt0='-50')
  assert (await perp(shared).margin()).available_qty('buy', D(100), D(0)) == 10


async def test_isolated_margin_is_refused(shared: Shared, fake: Any):
  """A market with an isolated position, or that only takes isolated orders; an isolated
  position in another market has its own margin."""
  serve(fake, isolated=2)
  with pytest.raises(NotSupported, match='isolated'):
    await perp(shared).margin()
  await perp(shared, 'ETH-PERP', 4).margin()
  serve(fake)
  shared.symbols['BTC-PERP'] = symbol('BTC-PERP', 2, isolated_only=True)
  with pytest.raises(NotSupported, match='only takes isolated'):
    await perp(shared).margin()


async def test_a_reduce_only_market_is_refused(shared: Shared, fake: Any):
  """Its status is read again a minute after the last read, not kept from the start."""
  serve(fake)
  row = symbol('BTC-PERP', 2, trading_status='soft_reduce_only')
  fake.gateway.symbols = AsyncMock(return_value={'symbols': {'BTC-PERP': row}})
  for _ in range(2):
    with pytest.raises(NotSupported, match='soft_reduce_only'):
      await perp(shared).margin()
  assert fake.gateway.symbols.await_count == 1


async def test_another_risk_price_is_refused(shared: Shared, fake: Any):
  """Health at a price other than the oracle's would need another margin."""
  serve(fake, kbtc='1')
  info = await fake.gateway.subaccount_info(subaccount=SENDER)
  info['spot_products'][1]['risk']['price_x18'] = raw(101)
  with pytest.raises(NotSupported, match='another price'):
    await spot(shared).margin()
  serve(fake)
  products = await fake.gateway.all_products()
  products['perp_products'][0]['risk']['price_x18'] = raw(101)
  with pytest.raises(NotSupported, match='another price'):
    await perp(shared).margin()


async def test_spot_orders_take_the_balances(shared: Shared, fake: Any):
  """A buy has the USDT0 the health allows; a sell the KBTC, never more than the
  position."""
  serve(fake, kbtc='2', health='660')
  margin = await spot(shared).margin()
  assert margin.available_qty('buy', D(100), D(0)) == 5
  assert margin.available_qty('sell', D(100), D(5)) == 2
  assert margin.available_qty('sell', D(100), D(1)) == 1
  assert margin.hold(D(2), D(100), D(0)).collateral_id == 'nado:spot:USDT0'


@pytest.mark.parametrize(
  'health,buy,sell', [('100', '1', '1.25'), ('0', '0', '0'), ('-1', '0', '0')]
)
async def test_health_bounds_spot_orders(
  shared: Shared, fake: Any, health: str, buy: str, sell: str
):
  """Each KBTC sold gives up 80 of health."""
  serve(fake, kbtc='2', btc='3', health=health)
  margin = await spot(shared).margin()
  assert margin.available_qty('buy', D(100), D(0)) == D(buy)
  assert min(margin.base.free_collateral, margin.quote.free_collateral) >= 0
  assert margin.available_qty('sell', D(100), D(5)) == D(sell)


async def test_spot_refuses_what_a_sale_could_unhedge(shared: Shared, fake: Any):
  """Next to a short perpetual a sale may lose more; `balances` still answers."""
  serve(fake, kbtc='2', btc='-1')
  with pytest.raises(NotSupported, match='short'):
    await spot(shared).margin()
  assert (await spot(shared).balances()).base.free == 2


async def test_spot_needs_the_weight(shared: Shared, fake: Any):
  """Without the product's row a held asset is not sized; an asset not held needs none."""
  for kbtc in ('2', '0'):
    serve(fake, kbtc=kbtc)
    info = await fake.gateway.subaccount_info(subaccount=SENDER)
    info['spot_products'].pop()
    if kbtc == '2':
      with pytest.raises(NotSupported, match='no weight'):
        await spot(shared).margin()
    else:
      assert (await spot(shared).margin()).base.free_collateral == 0


async def test_perpetual_requests(shared: Shared, fake: Any):
  """Four requests, shared by the markets under one `ttl`, plus the entry price of each
  position held; the price source is skipped without a cap."""
  shared_reads = ('subaccount_info', 'isolated_positions', 'all_products')
  calls = serve(fake, btc='3')
  cap(shared, 200000)
  markets = [perp(shared), perp(shared, 'ETH-PERP', 4)]
  for market in markets:
    await market.margin(ttl=MINUTE)
  assert calls == Counter(*[(*shared_reads, 'perp_prices', 'positions')])
  calls.clear()
  for market in markets:
    await market.margin()
  assert calls == Counter(2 * (*shared_reads, 'perp_prices')) + Counter(['positions'])
  calls = serve(fake)
  shared.symbols['BTC-PERP'] = symbol('BTC-PERP', 2)
  await perp(shared).margin()
  assert calls == Counter(shared_reads)


async def test_spot_requests(shared: Shared, fake: Any):
  """One request, shared under a `ttl`, and one per snapshot without."""
  calls = serve(fake, kbtc='1')
  for _ in range(2):
    await spot(shared).margin(ttl=MINUTE)
  assert calls == Counter(['subaccount_info'])
  for _ in range(2):
    await spot(shared).margin()
  assert calls == Counter(3 * ['subaccount_info'])


async def test_leverage_keeps_its_minute(shared: Shared, fake: Any):
  """The weights are still read once a minute, whatever the `ttl`."""
  calls = serve(fake)
  for _ in range(2):
    assert await perp(shared).leverage() == 10
  assert calls == Counter(['all_products'])
