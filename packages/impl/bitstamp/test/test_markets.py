"""Exchanges, market discovery, credentials and the methods that are not supported."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from typing_extensions import Awaitable, Callable, cast
from typed_bitstamp import NetworkError as ClientNetworkError
from typed_bitstamp.market.markets import MarketInfo

from tribulnation.bitstamp import BitstampMarket
from tribulnation.bitstamp.core import Shared
from tribulnation.bitstamp.market.markets import BitstampPerpMarket, BitstampSpotMarket
from tribulnation.sdk import AuthError, MarketSDK, NetworkError, accounts
from tribulnation.sdk.market import Order, SpotCollateralIds, SpotRules

from .conftest import Fake

NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)


async def test_markets_are_listed_by_name_and_kind(venue: BitstampMarket, fake: Fake):
  """Each exchange lists its own markets, disabled ones included, from one request."""
  spot, perp = await venue.spot_exchange('spot'), await venue.perp_exchange('perp')
  assert set(await spot.markets()) == {'BTC/USD', 'EUR/USD', 'ATOM/USD', 'PNUT/USD'}
  assert set(await perp.markets()) == {'BTC/USD-PERP', 'EUR/USD-PERP'}
  assert fake.market.requests == [('markets', {})]


async def test_concurrent_reads_share_the_markets_request(
  venue: BitstampMarket, fake: Fake
):
  """Callers arriving before the first reply wait for it."""
  await asyncio.gather(venue.market('spot:BTC/USD'), venue.market('perp:BTC/USD-PERP'))
  assert fake.market.requests == [('markets', {})]


@pytest.mark.parametrize(
  'change', [{'payoff_type': 'Inverse'}, {'contract_size': Decimal(10)}]
)
async def test_other_perpetuals_are_left_out(
  venue: BitstampMarket, fake: Fake, change: dict[str, object]
):
  """A perpetual whose amounts are not in base units is not listed nor opened."""
  fake.market.market_rows = [
    cast(MarketInfo, {**row, **change}) if row['name'] == 'BTC/USD-PERP' else row
    for row in fake.market.market_rows
  ]
  perp = await venue.exchange('perp')
  assert await perp.markets() == ['EUR/USD-PERP']
  with pytest.raises(ValueError, match='BTC/USD-PERP'):
    await perp.market('BTC/USD-PERP')


async def test_ids_and_kinds(venue: BitstampMarket):
  """IDs are the account, the exchange and Bitstamp's market name."""
  assert [e['id'] for e in await venue.exchanges()] == ['spot', 'perp']
  spot = await venue.market('spot:BTC/USD')
  perp = await venue.market('perp:BTC/USD-PERP')
  assert isinstance(spot, BitstampSpotMarket) and isinstance(perp, BitstampPerpMarket)
  assert (spot.id, spot.kind) == ('bitstamp:spot:BTC/USD', 'spot')
  assert (perp.id, perp.kind) == ('bitstamp:perp:BTC/USD-PERP', 'perp')


def test_account_id_replaces_the_venue_id():
  """Under a root SDK the first segment of an ID is the account key."""
  venue = BitstampMarket.new(account_id='main')
  assert (venue.venue_id, venue.account_id) == ('bitstamp', 'main')


@pytest.mark.parametrize(
  'market_id', ['spot:BTC/USD-PERP', 'perp:BTC/USD', 'spot:btcusd', 'future:BTC/USD']
)
async def test_unknown_ids_raise(venue: BitstampMarket, market_id: str):
  """A market opens only by name and in its own exchange; Bitstamp itself would answer
  an unknown symbol with other markets, or not at all."""
  with pytest.raises(ValueError, match='Unknown Bitstamp'):
    await venue.market(market_id)


async def test_a_failed_markets_request_is_not_cached(
  venue: BitstampMarket, fake: Fake
):
  """Client errors become the SDK's, and the next call asks again."""
  fake.market.errors = [ClientNetworkError('dropped')]
  spot = await venue.exchange('spot')
  with pytest.raises(NetworkError):
    await spot.markets()
  assert 'BTC/USD' in await spot.markets()


async def test_spot_rules(venue: BitstampMarket, fake: Fake):
  """From the list of markets. It has no standard fees and no largest order."""
  fake.client.credentials = None
  market = await venue.spot_market('spot:EUR/USD')
  assert await market.rules() == SpotRules(
    base='EUR',
    quote='USD',
    fee_asset='USD',
    tick_size=Decimal('0.00001'),
    step_size=Decimal('0.00001'),
    min_value=Decimal(10),
    api=True,
    details=fake.market.market_rows[0],
  )
  assert not (await (await venue.spot_market('spot:PNUT/USD')).rules()).api


@pytest.mark.parametrize('halted', ['trading', 'matching'])
async def test_rules_are_cached_until_refetched(
  venue: BitstampMarket, fake: Fake, halted: str
):
  """A halt and a listed tick show once the list is read again."""
  market = await venue.spot_market('spot:BTC/USD')
  fake.market.market_rows = [
    cast(MarketInfo, {**row, halted: 'Disabled', 'tick_size': Decimal('0.5')})
    for row in fake.market.market_rows
    if row['name'] == 'BTC/USD'
  ]
  before = await market.rules()
  assert (before.api, before.tick_size) == (True, Decimal('0.01'))
  after = await market.rules(refetch=True)
  assert (after.api, after.tick_size) == (False, Decimal('0.5'))
  assert fake.market.requests == [('markets', {})] * 2
  assert await (await venue.exchange('spot')).markets() == ['BTC/USD']


@pytest.mark.parametrize(
  'qty, asset, amount', [('0.01', 'USD', '100'), ('-0.01', 'BTC', '0.01')]
)
async def test_spot_orders_hold_an_asset_that_rules_name(
  venue: BitstampMarket, qty: str, asset: str, amount: str
):
  """A buy holds the counter currency and a sale the base; both IDs resolve."""
  market = await venue.spot_market('spot:BTC/USD')
  assert await market.collateral_ids() == SpotCollateralIds(
    base='bitstamp:spot:BTC', quote='bitstamp:spot:USD'
  )
  hold = await market.hold(qty=Decimal(qty), price=Decimal(10000))
  assert (hold.collateral_id, hold.amount) == (
    f'bitstamp:spot:{asset}',
    Decimal(amount),
  )
  collateral = await venue.collateral(f'spot:{asset}')
  balance = await (await venue.spot_exchange('spot')).balance(asset)
  assert (collateral.equity, collateral.free_collateral) == (
    balance.total,
    balance.free,
  )


async def test_perpetual_rules_say_why_they_are_not_supported(venue: BitstampMarket):
  """What Bitstamp's replies do not say is not guessed."""
  market = await venue.market('perp:BTC/USD-PERP')
  with pytest.raises(NotImplementedError, match='which asset perpetual fees'):
    await market.rules()


async def test_spot_fills_say_why_they_are_not_supported(venue: BitstampMarket):
  """Whether a fill was maker or taker is not guessed."""
  market = await venue.spot_market('spot:BTC/USD')
  with pytest.raises(NotImplementedError, match='maker or taker'):
    market.trades_history(NOW, NOW)
  with pytest.raises(NotImplementedError, match='maker or taker'):
    market.trades_stream()


ORDER: Order = {'type': 'LIMIT', 'qty': 1, 'price': 1}


async def test_a_public_venue_refuses_account_data_before_any_request(
  venue: BitstampMarket, fake: Fake
):
  """Without a key, every account read and order names the missing credentials."""
  fake.client.credentials = None
  spot = await venue.spot_exchange('spot')
  pair = await venue.spot_market('spot:BTC/USD')
  calls: list[Callable[[], Awaitable[object]]] = [
    lambda: spot.balance('BTC'),
    pair.balances,
    pair.delta,
    pair.fees,
    pair.open_orders,
    lambda: pair.query_order('1'),
    lambda: pair.place_order(ORDER),
    lambda: pair.replace_order('1', ORDER),
    lambda: pair.cancel_order('1'),
    pair.cancel_open_orders,
  ]
  for call in calls:
    with pytest.raises(AuthError, match='api_key'):
      await call()
  assert fake.private.requests == []


@pytest.mark.parametrize('public', [False, True])
async def test_perpetuals_are_public_data_only(
  venue: BitstampMarket, fake: Fake, public: bool
):
  """Every account read and order says so before any request, with a key or without."""
  if public:
    fake.client.credentials = None
  market = await venue.perp_market('perp:BTC/USD-PERP')
  fake.market.requests.clear()
  calls: list[Callable[[], Awaitable[object]]] = [
    market.fees,
    market.open_orders,
    lambda: market.query_order('1'),
    lambda: market.place_order(ORDER),
    lambda: market.replace_order('1', ORDER),
    lambda: market.cancel_order('1'),
    lambda: market.cancel_orders(['1']),
    market.cancel_open_orders,
    market.delta,
    market.position,
    market.perp_position,
    market.collateral,
    market.perp_collateral,
    market.collateral_id,
    market.available_notional,
    market.remaining_position_limit,
    market.leverage,
    lambda: market.set_leverage(Decimal(2)),
  ]
  for call in calls:
    with pytest.raises(NotImplementedError, match='public data only'):
      await call()
  for start in (market.trades_history, market.funding_payments):
    with pytest.raises(NotImplementedError, match='public data only'):
      start(NOW, NOW)
  with pytest.raises(NotImplementedError, match='public data only'):
    market.trades_stream()
  (failed,) = await market.place_orders([ORDER])
  assert isinstance(failed, NotImplementedError)
  exchange = await venue.perp_exchange('perp')
  with pytest.raises(NotImplementedError):
    await exchange.perp_collateral()
  assert fake.private.requests == [] and fake.market.requests == []


@pytest.mark.parametrize(
  'start,end',
  [
    (NOW.replace(tzinfo=None), NOW.replace(tzinfo=None)),
    (NOW, NOW - timedelta(hours=1)),
  ],
)
async def test_candle_bounds_are_checked_before_any_request(
  venue: BitstampMarket, start: datetime, end: datetime
):
  """Naive or reversed bounds are refused at once."""
  market = await venue.market('spot:BTC/USD')
  with pytest.raises(ValueError):
    market.candles('1h', start, end)


async def test_the_venue_owns_its_client():
  """Entering and leaving the venue opens and closes the client."""
  client = AsyncMock()
  client.__aexit__.return_value = False
  async with BitstampMarket(shared=Shared(client=client)):
    client.__aenter__.assert_awaited_once()
    client.__aexit__.assert_not_awaited()
  client.__aexit__.assert_awaited_once()


async def test_a_public_client_needs_no_credentials(monkeypatch: pytest.MonkeyPatch):
  """Building, entering and leaving a venue works without a key."""
  monkeypatch.delenv('BITSTAMP_API_KEY', raising=False)
  monkeypatch.delenv('BITSTAMP_API_SECRET', raising=False)
  async with BitstampMarket.new():
    pass


async def credentials_of(account: accounts.Bitstamp) -> tuple[str, str] | None:
  """The key and secret that the venue of an account signs with."""
  venue = await MarketSDK({'main': account}).venue('main')
  assert isinstance(venue, BitstampMarket)
  if (credentials := venue.shared.client.client.credentials) is not None:
    return credentials.api_key, credentials.api_secret


async def test_an_account_takes_its_key_from_the_arguments_or_the_environment(
  monkeypatch: pytest.MonkeyPatch,
):
  """`BITSTAMP_API_KEY` and `BITSTAMP_API_SECRET` are the defaults. The values are made
  up."""
  given = accounts.Bitstamp(api_key='key', api_secret='secret')
  assert await credentials_of(given) == ('key', 'secret')
  assert 'secret' not in repr(given)
  monkeypatch.setenv('BITSTAMP_API_KEY', 'env-key')
  monkeypatch.setenv('BITSTAMP_API_SECRET', 'env-secret')
  accounts.Bitstamp().verify_env_vars()
  assert await credentials_of(accounts.Bitstamp()) == ('env-key', 'env-secret')


async def test_only_a_public_account_needs_no_key(monkeypatch: pytest.MonkeyPatch):
  """A private account without its key or its secret fails before a client is built."""
  accounts.Bitstamp(public=True).verify_env_vars()
  assert await credentials_of(accounts.Bitstamp(public=True)) is None
  with pytest.raises(ValueError, match='BITSTAMP_API_KEY'):
    accounts.Bitstamp().verify_env_vars()
  monkeypatch.setenv('BITSTAMP_API_KEY', 'env-key')
  with pytest.raises(ValueError, match='BITSTAMP_API_SECRET'):
    accounts.Bitstamp().verify_env_vars()
  assert await credentials_of(accounts.Bitstamp(public=True)) is None


async def test_a_public_account_uses_no_key(monkeypatch: pytest.MonkeyPatch):
  """Neither one given nor one of the environment, so it can never trade."""
  monkeypatch.setenv('BITSTAMP_API_KEY', 'env-key')
  monkeypatch.setenv('BITSTAMP_API_SECRET', 'env-secret')
  assert await credentials_of(accounts.Bitstamp(public=True)) is None
  given = accounts.Bitstamp(public=True, api_key='key', api_secret='secret')
  assert await credentials_of(given) is None
