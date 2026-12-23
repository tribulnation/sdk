"""Exchanges, market discovery and the methods that are not supported."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from typing_extensions import cast
from typed_bitstamp import NetworkError as ClientNetworkError
from typed_bitstamp.market.markets import MarketInfo

from tribulnation.bitstamp import BitstampMarket
from tribulnation.bitstamp.core import Shared
from tribulnation.bitstamp.market.markets import BitstampPerpMarket, BitstampSpotMarket
from tribulnation.sdk import NetworkError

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


@pytest.mark.parametrize('market_id', ['spot:BTC/USD', 'perp:BTC/USD-PERP'])
async def test_unsupported_methods_say_why(venue: BitstampMarket, market_id: str):
  """Fee assets are not guessed, and account reads need more than public data."""
  market = await venue.market(market_id)
  with pytest.raises(NotImplementedError, match='which asset fees'):
    await market.rules()
  with pytest.raises(NotImplementedError, match='public data only'):
    await market.query_order('1')
  with pytest.raises(NotImplementedError, match='public data only'):
    await market.delta()


async def test_funding_is_not_supported(venue: BitstampMarket):
  """The interval and the sign of a rate are not in Bitstamp's API."""
  perp = await (await venue.perp_exchange('perp')).market('BTC/USD-PERP')
  with pytest.raises(NotImplementedError, match='funding interval'):
    await perp.next_funding()
  with pytest.raises(NotImplementedError, match='which side pays'):
    await perp.funding_rates()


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
