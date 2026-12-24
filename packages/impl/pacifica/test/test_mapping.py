"""Pacifica's market and account rows as SDK values."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from typing_extensions import Any, cast

import pytest
from typed_pacifica import Pacifica

from tribulnation.pacifica import PacificaMarket
from tribulnation.pacifica.core import Shared
from tribulnation.sdk.core import ApiError, AuthError

T0 = datetime(2026, 12, 23, 10, 20, 30, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


def listing(symbol: str, kind: str = 'perpetual') -> dict[str, Any]:
  """A `markets.info` row."""
  return {
    'symbol': symbol,
    'instrument_type': kind,
    'tick_size': Decimal(1),
    'lot_size': Decimal('0.00001'),
    'min_tick': Decimal(0),
    'max_tick': Decimal(1000000),
    'min_order_size': Decimal(10),
    'max_order_size': Decimal(5000000),
    'max_leverage': 50,
  }


def price(symbol: str) -> dict[str, Any]:
  """A `markets.prices` row, its volume and open interest counting both sides."""
  return {
    'symbol': symbol,
    'oracle': Decimal(50000),
    'mark': Decimal(50010),
    'funding': Decimal('0.0001'),
    'next_funding': Decimal('-0.0002'),
    'open_interest': Decimal(400),
    'volume_24h': Decimal(3000000),
    'timestamp': T0,
  }


def position(**overrides: Any) -> dict[str, Any]:
  """An `account.positions` row: a cross BTC short."""
  row: dict[str, Any] = {
    'symbol': 'BTC',
    'side': 'ask',
    'amount': Decimal('0.1'),
    'entry_price': Decimal(49000),
    'liquidation_price': Decimal(90000),
    'isolated': False,
  }
  return row | overrides


def info(**overrides: Any) -> dict[str, Any]:
  """An `account.info` reply."""
  row: dict[str, Any] = {
    'cross_account_equity': Decimal(1000),
    'available_to_spend': Decimal(900),
    'total_margin_used': Decimal(100),
    'cross_mmr': Decimal(50),
    'maker_fee': Decimal('-0.00005'),
    'taker_fee': Decimal('0.0004'),
  }
  return row | overrides


def venue(*positions: dict[str, Any], **account: Any) -> tuple[PacificaMarket, Any]:
  """A venue over a fake client holding `positions`, and that client."""
  tiers: list[dict[str, Any]] = [
    {
      'level': level,
      'maker_fee_rate': Decimal(maker),
      'taker_fee_rate': Decimal('0.0004'),
    }
    for level, maker in ((1, '0.0001'), (0, '0.00015'))
  ]
  client = SimpleNamespace(
    markets=SimpleNamespace(
      info=AsyncMock(
        return_value=[listing('BTC'), listing('ETH'), listing('SOL-USDC', 'spot')]
      ),
      prices=AsyncMock(return_value=[price('BTC'), price('ETH'), price('SOL-USDC')]),
      fee_levels=AsyncMock(return_value=tiers),
    ),
    account=SimpleNamespace(
      info=AsyncMock(return_value=info(**account)),
      positions=AsyncMock(return_value={'data': list(positions)}),
      settings=AsyncMock(
        return_value={'margin_settings': [{'symbol': 'BTC', 'leverage': 7}]}
      ),
      update_leverage=AsyncMock(return_value={'success': True}),
    ),
  )
  shared = Shared(client=cast(Pacifica, client), address='addr')
  return PacificaMarket(shared=shared), client


async def test_only_perpetuals_are_served():
  """The spot market is neither listed nor opened; unknown symbols raise."""
  v, _ = venue()
  assert await v.perp.markets() == ['BTC', 'ETH']
  assert (await v.perp.market('BTC')).id == 'pacifica:perp:BTC'
  for symbol in ('SOL-USDC', 'btc'):
    with pytest.raises(ValueError):
      await v.perp.market(symbol)
  with pytest.raises(ValueError):
    await v.exchange('spot')


async def test_stats_and_tickers_halve_double_counted_figures():
  """Open interest and volume count both sides, so half is reported; the funding is the
  current hour's estimate, paid at the next full hour."""
  v, client = venue()
  stats = await v.perp.perp_stats(['BTC', 'nope'], ttl=MINUTE)
  assert list(stats) == ['BTC']
  btc = stats['BTC']
  assert (btc.index, btc.mark) == (Decimal(50000), Decimal(50010))
  assert btc.open_interest == 200
  assert btc.funding == Decimal('-0.0002')
  assert btc.next_funding_time == datetime(2026, 12, 23, 11, tzinfo=timezone.utc)
  tickers = await v.perp.tickers(ttl=MINUTE)
  assert list(tickers) == ['BTC', 'ETH']
  assert tickers['BTC'].quote_volume_24h == 1500000 and tickers['BTC'].last is None
  assert client.markets.prices.await_count == 1
  assert await v.perp.tickers([]) == {}


async def test_index_and_next_funding():
  """The oracle price and the current hour's estimate."""
  v, _ = venue()
  market = await v.perp.market('BTC')
  assert await market.index() == 50000
  funding = await market.next_funding()
  assert funding.rate == Decimal('-0.0002') and funding.interval == timedelta(hours=1)


async def test_rules():
  """A zero price bound is no bound; fees are the lowest tier's."""
  v, client = venue()
  market = await v.perp.market('BTC')
  rules = await market.rules()
  assert rules.api and rules.min_value == 10 and rules.max_qty is None
  assert rules.fixed_min_price is None and rules.fixed_max_price == 1000000
  assert rules.fees is not None and rules.fees.maker_buy == Decimal('0.00015')
  await market.rules()
  assert client.markets.info.await_count == client.markets.fee_levels.await_count == 1
  await market.rules(refetch=True)
  assert client.markets.info.await_count == client.markets.fee_levels.await_count == 2


async def test_fees_keep_rebates():
  """The account's one maker and taker rate, negative for a rebate."""
  v, _ = venue()
  fees = await (await v.perp.market('BTC')).fees()
  assert (fees.maker_sell, fees.taker_buy) == (Decimal('-0.00005'), Decimal('0.0004'))


async def test_positions_are_signed():
  """`ask` is a short; no row is flat; a liquidation price that is null or not positive
  is `None`."""
  v, _ = venue(
    position(),
    position(symbol='ETH', side='bid', liquidation_price=Decimal(-5)),
  )
  btc = await (await v.perp.market('BTC')).perp_position()
  assert (btc.size, btc.entry_price) == (Decimal('-0.1'), 49000)
  assert btc.liquidation_price == 90000
  eth = await (await v.perp.market('ETH')).perp_position()
  assert eth.size == Decimal('0.1') and eth.liquidation_price is None
  v, _ = venue()
  assert (await (await v.perp.market('BTC')).perp_position()).size == 0


async def test_collateral():
  """The account's cross bucket, its leverage the notional at the mark over the equity."""
  v, _ = venue(position())
  bucket = await v.perp.perp_collateral()
  assert (bucket.equity, bucket.free_collateral) == (1000, 900)
  assert (bucket.initial_margin, bucket.maintenance_margin) == (100, 50)
  assert bucket.leverage == Decimal('5.001') and bucket.margin_mode == 'cross'


async def test_flat_collateral_reads_no_prices():
  """Without positions the leverage is 0."""
  v, client = venue()
  assert (await v.perp.perp_collateral()).leverage == 0
  client.markets.prices.assert_not_awaited()


async def test_isolated_positions_raise():
  """An isolated position, in any market, makes the bucket unknown."""
  v, _ = venue(position(isolated=True))
  market = await v.perp.market('ETH')
  with pytest.raises(NotImplementedError):
    await market.perp_collateral()
  with pytest.raises(NotImplementedError):
    await market.available_notional()


async def test_missing_equity_raises():
  """A null cross equity is never read as zero."""
  v, _ = venue(cross_account_equity=None)
  with pytest.raises(ApiError):
    await v.perp.perp_collateral()


async def test_leverage():
  """A market's setting, else its maximum; setting it drops the shared read."""
  v, client = venue()
  btc, eth = await v.perp.market('BTC'), await v.perp.market('ETH')
  assert await btc.leverage(ttl=MINUTE) == 7 and await eth.leverage(ttl=MINUTE) == 50
  assert client.account.settings.await_count == 1
  await btc.set_leverage(Decimal('10.0'))
  client.account.update_leverage.assert_awaited_once_with('BTC', leverage=10)
  await btc.leverage(ttl=MINUTE)
  assert client.account.settings.await_count == 2


@pytest.mark.parametrize('leverage', ['0', '-2', '2.5', '51'])
async def test_leverage_is_checked_before_signing(leverage: str):
  """Fractions, non-positive values and values above the maximum send nothing."""
  v, client = venue()
  with pytest.raises(ValueError):
    await (await v.perp.market('BTC')).set_leverage(Decimal(leverage))
  client.account.update_leverage.assert_not_awaited()


async def test_account_reads_need_an_address():
  """A client with neither an address nor a key raises before any request."""
  _, client = venue()
  market = await PacificaMarket(shared=Shared(client=client)).perp.market('BTC')
  with pytest.raises(AuthError):
    await market.perp_position()
  with pytest.raises(AuthError):
    async with market.trades_stream():
      pass
  client.account.positions.assert_not_awaited()


def test_an_address_never_picks_up_a_key(monkeypatch: pytest.MonkeyPatch):
  """An address-only venue stays read-only whatever the environment holds."""
  monkeypatch.setenv('PACIFICA_PRIVATE_KEY', 'not read')
  shared = PacificaMarket.new(address='addr').shared
  assert shared.address == 'addr'
  assert shared.client.api.credentials.signer is None
