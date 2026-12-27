"""Discovery, rules, prices, funding and the account's fees and leverage."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from tribulnation.ondo_perps import OndoPerpsMarket
from tribulnation.sdk import ApiError, AuthError
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import Fees, SpotRules

from .conftest import Fake

BTC = 'perp:BTC-USD.P'
SPY = 'spot:SPY-USDC'
HOUR = timedelta(hours=1)


async def test_markets(venue: OndoPerpsMarket, fake: Fake):
  """Both exchanges come from one read."""
  assert [e['id'] for e in await venue.exchanges()] == ['perp', 'spot']
  assert await venue.perp.markets() == ['AAVE-USD.P', 'BNB-USD.P', 'BTC-USD.P']
  assert await venue.spot.markets() == ['SPYon-USDC', 'QQQon-USDC', 'SPY-USDC']
  assert len(fake.asked('/v1/markets')) == 1


@pytest.mark.parametrize('id', ['perp:SPY-USDC', 'spot:BTC-USD.P', 'swap:BTC-USD.P'])
async def test_unknown_market(venue: OndoPerpsMarket, id: str):
  """A market is only on its own exchange."""
  with pytest.raises(ValueError, match='Unknown Ondo Perps'):
    await venue.market(id)


async def test_ids(venue: OndoPerpsMarket):
  """Perpetuals are margined from a wallet of their own."""
  assert (await venue.market(BTC)).id == 'ondo-perps:perp:BTC-USD.P'
  assert await venue.collateral_id(BTC) == 'ondo-perps:perp'
  ids = await venue.collateral_ids(SPY)
  assert (ids.base, ids.quote) == ('ondo-perps:spot:SPY', 'ondo-perps:spot:USDC')


async def test_perp_rules(public: OndoPerpsMarket):
  """The lowest tier's fees, whatever the account pays."""
  rules = await public.rules('perp:AAVE-USD.P')
  assert (rules.fee_asset, rules.api) == ('USDC', True)
  assert (rules.tick_size, rules.step_size) == (Decimal('0.01'), Decimal('0.01'))
  assert rules.fees == Fees.symmetric(maker=Decimal('0.0002'), taker=Decimal('0.0005'))


async def test_spot_rules(public: OndoPerpsMarket, fake: Fake):
  """A market with rates of its own has those; a disabled one is not tradable."""
  rows = fake.replies['/v1/markets']['result']['spot']['tradingPairs']
  rows.append({**rows[2], 'market': 'OPAIPon-USDC'})
  rules = await public.rules(SPY)
  assert isinstance(rules, SpotRules)
  assert (rules.base, rules.quote, rules.fee_asset) == ('SPY', 'USDC', None)
  assert rules.fees == Fees.symmetric(maker=Decimal('0.0002'), taker=Decimal('0.0006'))
  own = await public.rules('spot:OPAIPon-USDC')
  assert own.fees == Fees.symmetric(maker=Decimal('0.0025'), taker=Decimal('0.005'))
  assert not (await public.rules('spot:SPYon-USDC')).api


async def test_a_halted_market_is_not_tradable(public: OndoPerpsMarket, fake: Fake):
  """Whatever its `disabled` flag says."""
  listed = fake.replies['/v1/markets']['result']
  for kind, id in (('perps', BTC), ('spot', SPY)):
    for row in listed[kind]['tradingPairs']:
      row['tradingState'] = 'HALTED'
    assert not (await public.rules(id, refetch=True)).api


async def test_rules_without_a_fee_schedule(public: OndoPerpsMarket, fake: Fake):
  """Tiers can be published before they apply."""
  fake.replies['/v1/perps/fee_tiers']['result']['enabled'] = False
  assert (await public.rules(BTC)).fees is None


async def test_rules_are_cached_until_refetched(public: OndoPerpsMarket, fake: Fake):
  """`refetch` reads the listing and the fee schedule again."""
  for refetch in (False, False, True):
    await public.rules(BTC, refetch=refetch)
  assert len(fake.asked('/v1/markets')) == len(fake.asked('/v1/perps/fee_tiers')) == 2


async def test_a_new_listing_is_found_within_the_hour(
  public: OndoPerpsMarket, fake: Fake, monkeypatch: pytest.MonkeyPatch
):
  """The market list is reused for an hour, then read again."""
  await public.perp.markets()
  rows = fake.replies['/v1/markets']['result']['perps']['tradingPairs']
  rows.append({**rows[0], 'market': 'NEW-USD.P'})
  assert 'NEW-USD.P' not in await public.perp.markets()
  loop = asyncio.get_running_loop()
  now = loop.time
  monkeypatch.setattr(loop, 'time', lambda: now() + 3600)
  assert (await public.perp.market('NEW-USD.P')).market_id == 'NEW-USD.P'


async def test_tickers(public: OndoPerpsMarket):
  """Zero prices mean there is none."""
  tickers = await public.spot.tickers()
  assert (tickers['SPYon-USDC'].last, tickers['SPYon-USDC'].bid) == (None, None)
  spy = tickers['SPY-USDC']
  assert (spy.bid, spy.ask) == (Decimal('737.28'), Decimal('737.29'))
  assert (spy.base_volume_24h, spy.bid_qty) == (Decimal('6.56'), None)
  assert list(await public.perp.tickers(['BTC-USD.P'])) == ['BTC-USD.P']


async def test_perp_stats(public: OndoPerpsMarket):
  """The index is the oracle price, not the staler one of the contracts read. A market
  in only one of the two reads is left out."""
  stats = await public.perp.perp_stats()
  assert list(stats) == ['AAVE-USD.P']
  aave = stats['AAVE-USD.P']
  assert aave.index == Decimal('94.164090962500012')
  assert (aave.mark, aave.open_interest) == (Decimal('94.13'), Decimal('110.08'))
  assert (aave.funding, aave.funding_interval) == (Decimal('0.0000125'), HOUR)
  assert aave.next_funding_time == datetime(2026, 12, 26, 23, tzinfo=timezone.utc)


async def test_index_and_next_funding(public: OndoPerpsMarket, fake: Fake):
  """The oracle price, and the estimate for the current hour."""
  market = await public.perp.market('AAVE-USD.P')
  assert await market.index() == Decimal('94.164090962500012')
  funding = await market.next_funding()
  assert (funding.rate, funding.interval) == (Decimal('0.0000063'), HOUR)
  assert funding.time == datetime(2026, 12, 26, 23, tzinfo=timezone.utc)
  assert fake.asked('/v1/perps/funding_rates') == [{'market': 'AAVE-USD.P'}]


async def test_account_fees_and_leverage(venue: OndoPerpsMarket):
  """What the account pays, and its setting on the market."""
  market = await venue.perp.market('AAVE-USD.P')
  account = Fees.symmetric(maker=Decimal('0.00015'), taker=Decimal('0.00035'))
  assert await market.fees() == account
  assert await (await venue.market(SPY)).fees() == Fees.symmetric(
    maker=Decimal(0), taker=Decimal(0)
  )
  assert await (await venue.perp.market('BTC-USD.P')).leverage() == Decimal('40')


async def test_a_listed_market_without_data(venue: OndoPerpsMarket, fake: Fake):
  """A reply can leave out a market that is listed."""
  fake.replies['/v1/perps/mark_prices']['result'] = {}
  fake.replies['/v1/perps/leverage']['result'] = []
  market = await venue.perp.market('BNB-USD.P')
  for read in (market.index, market.fees, market.leverage):
    with pytest.raises(MissingData):
      await read()


async def test_account_reads_need_a_key(public: OndoPerpsMarket, fake: Fake):
  """Candles too. Nothing is sent."""
  market = await public.perp.market('BTC-USD.P')
  start = datetime(2026, 12, 1, tzinfo=timezone.utc)
  with pytest.raises(AuthError):
    await market.candles('1h', start, start + HOUR)
  with pytest.raises(AuthError):
    await market.fees()
  with pytest.raises(AuthError):
    await market.leverage()
  assert [path for path, _ in fake.requests] == ['/v1/markets']


async def test_a_failed_read_raises_the_sdk_error(public: OndoPerpsMarket, fake: Fake):
  """Client errors become the SDK's."""
  market = await public.perp.market('BTC-USD.P')
  fake.failures.append(502)
  with pytest.raises(ApiError):
    await market.index()


async def test_trading_is_not_supported(venue: OndoPerpsMarket, fake: Fake):
  """An order raises before anything is sent."""
  market = await venue.market(BTC)
  with pytest.raises(NotImplementedError, match='orders are not supported yet'):
    await market.place_order({'type': 'LIMIT', 'price': '1', 'qty': '1'})
  with pytest.raises(NotImplementedError, match='orders are not supported yet'):
    await market.cancel_order('1')
  assert [path for path, _ in fake.requests] == ['/v1/markets']
