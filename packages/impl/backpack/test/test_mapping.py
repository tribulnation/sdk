"""Backpack's market and account rows as SDK values."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from typing_extensions import Any, cast

import pytest
from typed_backpack import Backpack

from tribulnation.backpack import BackpackMarket
from tribulnation.backpack.core import Shared
from tribulnation.sdk.core import MissingData

T0 = datetime(2026, 12, 27, 2, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


def listing(symbol: str, **overrides: Any) -> dict[str, Any]:
  """A `markets.list` row; a perpetual when the symbol says so."""
  perp = symbol.endswith('_PERP')
  band = {'minMultiplier': Decimal('0.9'), 'maxMultiplier': Decimal('1.1')}
  row: dict[str, Any] = {
    'symbol': symbol,
    'baseSymbol': symbol.split('_')[0],
    'quoteSymbol': 'USDC',
    'marketType': 'PERP' if perp else 'SPOT',
    'visible': True,
    'orderBookState': 'Open',
    'fundingInterval': 3600000 if perp else None,
    'imfFunction': {'type': 'sqrt', 'base': Decimal('0.02'), 'factor': Decimal(0)},
    'filters': {
      'price': {
        'tickSize': Decimal('0.01'),
        'minPrice': Decimal('0.01'),
        'maxPrice': None,
        'minMultiplier': Decimal('0.25'),
        'maxMultiplier': Decimal(2),
        'meanMarkPriceBand': band if perp else None,
      },
      'quantity': {
        'stepSize': Decimal('0.1'),
        'minQuantity': Decimal('0.2'),
        'maxQuantity': None,
      },
    },
  }
  return row | overrides


def price(symbol: str, **overrides: Any) -> dict[str, Any]:
  """A `futures.mark_prices` row."""
  row: dict[str, Any] = {
    'symbol': symbol,
    'indexPrice': Decimal(100),
    'markPrice': Decimal(101),
    'fundingRate': Decimal('-0.0001'),
    'nextFundingTimestamp': T0,
  }
  return row | overrides


def position(symbol: str, **overrides: Any) -> dict[str, Any]:
  """A `position.list` row: a short of 2."""
  row: dict[str, Any] = {
    'symbol': symbol,
    'netQuantity': Decimal(-2),
    'entryPrice': Decimal(90),
    'markPrice': Decimal(100),
    'estLiquidationPrice': Decimal(150),
  }
  return row | overrides


def venue() -> tuple[BackpackMarket, Any]:
  """A venue over a fake client, and that client."""
  ticker = {'lastPrice': Decimal(99), 'volume': Decimal(7), 'quoteVolume': Decimal(693)}
  client = SimpleNamespace(
    markets=SimpleNamespace(
      list=AsyncMock(
        return_value=[
          listing('SOL_USDC'),
          listing('SOL_USDC_PERP'),
          listing('BTC_USDC_PERP', orderBookState='PostOnly'),
          listing('OLD_USDC_PERP', orderBookState='Closed'),
          listing('SOON_USDC_PERP', visible=False),
        ]
      ),
      tickers=AsyncMock(
        return_value=[{'symbol': s, **ticker} for s in ('SOL_USDC', 'SOL_USDC_PERP')]
      ),
    ),
    futures=SimpleNamespace(
      mark_prices=AsyncMock(
        return_value=[
          price('SOL_USDC_PERP'),
          price('BTC_USDC_PERP', indexPrice=None),
          price('SOON_USDC_PERP', fundingRate=None),
        ]
      ),
      open_interest=AsyncMock(
        return_value=[{'symbol': 'SOL_USDC_PERP', 'openInterest': Decimal(400)}]
      ),
    ),
    account=SimpleNamespace(
      get=AsyncMock(
        return_value={
          'leverageLimit': Decimal(10),
          'spotMakerFee': Decimal(8),
          'spotTakerFee': Decimal(10),
          'futuresMakerFee': Decimal('-0.5'),
          'futuresTakerFee': Decimal(5),
        }
      )
    ),
    capital=SimpleNamespace(
      balances=AsyncMock(
        return_value={
          'SOL': {'available': Decimal(3), 'locked': Decimal(1), 'staked': Decimal(2)}
        }
      ),
      collateral=AsyncMock(
        return_value={
          'netEquity': Decimal(1000),
          'netEquityAvailable': Decimal(900),
          'netEquityLocked': Decimal(100),
          'netExposureFutures': Decimal(400),
          'borrowLiability': Decimal(0),
          'marginFraction': Decimal('0.5'),
          'mmf': Decimal('0.0125'),
        }
      ),
    ),
    borrow_lend=SimpleNamespace(positions=AsyncMock(return_value=[])),
    position=SimpleNamespace(
      list=AsyncMock(
        return_value=[
          position('SOL_USDC_PERP'),
          position(
            'BTC_USDC_PERP', netQuantity=Decimal(2), estLiquidationPrice=Decimal(0)
          ),
        ]
      )
    ),
  )
  return BackpackMarket(shared=Shared(client=cast(Backpack, client))), client


async def test_each_exchange_serves_its_own_open_markets():
  """Closed and hidden markets are not listed, but still open by symbol."""
  v, _ = venue()
  assert await v.spot.markets() == ['SOL_USDC']
  assert await v.perp.markets() == ['SOL_USDC_PERP', 'BTC_USDC_PERP']
  assert (await (await v.perp.market('OLD_USDC_PERP')).rules()).api is False
  for exchange, symbol in ((v.spot, 'SOL_USDC_PERP'), (v.perp, 'SOL_USDC')):
    with pytest.raises(ValueError, match='Unknown Backpack'):
      await exchange.market(symbol)
  with pytest.raises(ValueError, match='Unknown Backpack exchange'):
    await v.exchange('futures')


async def test_rules():
  """The market's filters, a perpetual's narrower price band included; only a spot market's
  fee asset is unknown."""
  v, _ = venue()
  spot = await (await v.spot.market('SOL_USDC')).rules()
  assert (spot.tick_size, spot.step_size, spot.fixed_min_qty) == (
    Decimal('0.01'),
    Decimal('0.1'),
    Decimal('0.2'),
  )
  assert (spot.rel_min_price, spot.rel_max_price) == (Decimal('0.25'), 2)
  sol = await (await v.perp.market('SOL_USDC_PERP')).rules()
  assert (sol.rel_min_price, sol.rel_max_price) == (Decimal('0.9'), Decimal('1.1'))
  assert (spot.base, spot.quote, spot.fee_asset, spot.api) == (
    'SOL',
    'USDC',
    None,
    True,
  )
  perp = await (await v.perp.market('BTC_USDC_PERP')).rules()
  assert (perp.fee_asset, perp.api) == ('USDC', True)


async def test_tickers():
  """Each exchange answers for its own markets, and a selection reads nothing else."""
  v, client = venue()
  [(symbol, ticker)] = (await v.perp.tickers()).items()
  assert symbol == 'SOL_USDC_PERP'
  assert (ticker.last, ticker.base_volume_24h, ticker.quote_volume_24h) == (99, 7, 693)
  client.markets.tickers.reset_mock()
  assert await v.perp.tickers(['SOL_USDC']) == {}
  client.markets.tickers.assert_not_awaited()


async def test_perp_stats_and_funding():
  """The estimate for the running interval; a market without an index is left out."""
  v, _ = venue()
  [(symbol, stats)] = (await v.perp.perp_stats()).items()
  assert symbol == 'SOL_USDC_PERP'
  assert (stats.index, stats.mark, stats.open_interest) == (100, 101, 400)
  assert (stats.funding, stats.next_funding_time) == (Decimal('-0.0001'), T0)
  assert stats.funding_interval == timedelta(hours=1)
  sol = await v.perp.market('SOL_USDC_PERP')
  funding = await sol.next_funding()
  assert (funding.rate, funding.time) == (Decimal('-0.0001'), T0)
  assert await sol.index() == 100
  with pytest.raises(MissingData):
    await (await v.perp.market('BTC_USDC_PERP')).index()
  with pytest.raises(MissingData):
    await (await v.perp.market('OLD_USDC_PERP')).next_funding()
  with pytest.raises(MissingData):
    await (await v.perp.market('SOON_USDC_PERP')).next_funding()


async def test_stats_without_funding():
  """A market without funding keeps its prices, and every other market its stats."""
  v, client = venue()
  client.futures.mark_prices.return_value = [
    price('SOL_USDC_PERP', fundingRate=None),
    price('BTC_USDC_PERP'),
  ]
  stats = await v.perp.perp_stats()
  assert stats['SOL_USDC_PERP'].funding is None
  assert stats['BTC_USDC_PERP'].funding is not None


async def test_fees_are_basis_points():
  """Each kind of market has its own rates; a negative one is a rebate."""
  v, _ = venue()
  spot = await (await v.spot.market('SOL_USDC')).fees()
  perp = await (await v.perp.market('SOL_USDC_PERP')).fees()
  assert (spot.maker_buy, spot.taker_sell) == (Decimal('0.0008'), Decimal('0.001'))
  assert (perp.maker_buy, perp.taker_sell) == (Decimal('-0.00005'), Decimal('0.0005'))


async def test_balances():
  """The total counts what orders lock and what is staked; no row is zero."""
  v, _ = venue()
  held = await (await v.spot.market('SOL_USDC')).balances()
  assert (held.base.total, held.base.free) == (6, 3)
  assert (held.quote.total, held.quote.free) == (0, 0)
  assert (await v.spot.balance('SOL')).total == 6


async def test_positions_and_collateral():
  """Signed positions, and one bucket whose leverage counts every position."""
  v, client = venue()
  sol = await v.perp.market('SOL_USDC_PERP')
  short = await sol.perp_position()
  assert (short.size, short.entry_price, short.liquidation_price) == (-2, 90, 150)
  long = await (await v.perp.market('BTC_USDC_PERP')).perp_position()
  assert (long.size, long.liquidation_price) == (2, None)
  flat = await (await v.perp.market('OLD_USDC_PERP')).perp_position()
  assert flat.size == 0
  bucket = await sol.perp_collateral()
  assert (bucket.equity, bucket.free_collateral) == (1000, 900)
  assert (bucket.initial_margin, bucket.maintenance_margin) == (100, 25)
  assert (bucket.leverage, bucket.margin_mode) == (Decimal('0.4'), 'cross')
  assert await v.perp.perp_collateral() == bucket
  assert await sol.collateral_id() == 'backpack:spot:USDC'
  client.position.list.assert_awaited_with(market_type='PERP')


async def test_lent_assets_are_held_but_not_free():
  """Lending moves an asset out of the wallet; a debt is not subtracted."""
  v, client = venue()
  client.borrow_lend.positions.return_value = [
    {'symbol': 'SOL', 'netQuantity': Decimal(4)},
    {'symbol': 'USDC', 'netQuantity': Decimal(-9)},
  ]
  held = await (await v.spot.market('SOL_USDC')).balances()
  assert (held.base.total, held.base.free) == (10, 3)
  assert held.quote.total == 0


async def test_maintenance_margin_without_a_margin_fraction():
  """Zero without exposure; with a borrow it raises rather than look safe."""
  v, client = venue()
  info = client.capital.collateral.return_value
  info |= {'marginFraction': None, 'netExposureFutures': Decimal(0)}
  assert (await v.perp.perp_collateral()).maintenance_margin == 0
  info['borrowLiability'] = Decimal(50)
  with pytest.raises(MissingData):
    await v.perp.perp_collateral()


@pytest.mark.parametrize('symbol', ['SOL_USDC_PERP', 'BTC_USDC_PERP'])
async def test_isolated_positions_are_refused(symbol: str):
  """Another subaccount's position is neither merged nor taken for the account's."""
  v, client = venue()
  client.position.list.return_value = [
    position('SOL_USDC_PERP'),
    position(symbol, subaccountId=7),
  ]
  with pytest.raises(NotImplementedError):
    await (await v.perp.market('SOL_USDC_PERP')).perp_position()


async def test_leverage_is_the_lower_limit():
  """The account's limit, or the market's where its initial margin allows less."""
  v, client = venue()
  sol = await v.perp.market('SOL_USDC_PERP')
  assert await sol.leverage() == 10
  assert await sol.available_notional() == 9000
  client.account.get.return_value['leverageLimit'] = Decimal(100)
  assert await sol.leverage() == 50
  with pytest.raises(NotImplementedError):
    await sol.set_leverage(Decimal(5))


async def test_shared_reads():
  """A `ttl` shares one read between markets; without one each call asks again."""
  v, client = venue()
  sol = await v.perp.market('SOL_USDC_PERP')
  btc = await v.perp.market('BTC_USDC_PERP')
  await sol.perp_position(ttl=MINUTE)
  await btc.perp_position(ttl=MINUTE)
  assert client.position.list.await_count == 1
  await sol.perp_position()
  assert client.position.list.await_count == 2
  assert client.markets.list.await_count == 1
