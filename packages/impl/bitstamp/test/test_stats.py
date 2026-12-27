"""Tickers, perpetual stats and index prices."""

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from typed_bitstamp import NetworkError as ClientNetworkError

from tribulnation.bitstamp import BitstampMarket
from tribulnation.sdk import NetworkError
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import PerpStats, Ticker

from .conftest import Fake

MINUTE = timedelta(minutes=1)
BTC_STATS = PerpStats(
  index=Decimal('46811.206666666665'),
  mark=Decimal('46831.34201095'),
  open_interest=Decimal('528.26187'),
)


def operations(fake: Fake) -> list[str]:
  """The operations requested so far, in order."""
  return [operation for operation, _ in fake.market.requests]


def drop_index(fake: Fake, name: str):
  """Remove the index price from one market's bulk ticker."""
  for row in fake.market.ticker_rows:
    if row['market'] == name:
      row.pop('index_price', None)


async def test_tickers_are_split_by_kind(venue: BitstampMarket):
  """Each exchange has only its own markets. `EUR/USD` is spot, although its ticker has
  an index price."""
  spot = await (await venue.exchange('spot')).tickers()
  perp = await venue.perp_exchange('perp')
  assert set(spot) == {'BTC/USD', 'EUR/USD', 'ATOM/USD', 'PNUT/USD'}
  assert set(await perp.tickers()) == {'BTC/USD-PERP', 'EUR/USD-PERP'}
  assert set(await perp.perp_stats()) == {'BTC/USD-PERP', 'EUR/USD-PERP'}


async def test_ticker_fields(venue: BitstampMarket):
  """Prices and base volume; Bitstamp sends no sizes and no quote volume."""
  spot = await venue.exchange('spot')
  assert await spot.tickers(['BTC/USD']) == {
    'BTC/USD': Ticker(
      last=Decimal('46802.67'),
      bid=Decimal('46802.66'),
      ask=Decimal('46802.67'),
      base_volume_24h=Decimal('2190.13792311'),
    )
  }


async def test_an_empty_side_is_none_and_no_volume_is_zero(venue: BitstampMarket):
  """`ATOM/USD` has no asks, `PNUT/USD` no orders, and neither traded."""
  spot = await venue.exchange('spot')
  assert await spot.tickers(['ATOM/USD', 'PNUT/USD']) == {
    'ATOM/USD': Ticker(
      last=Decimal('0.9488'), bid=Decimal('0.8001'), base_volume_24h=Decimal(0)
    ),
    'PNUT/USD': Ticker(last=Decimal('0.0211'), base_volume_24h=Decimal(0)),
  }


async def test_other_names_are_left_out(venue: BitstampMarket):
  """Unknown markets and markets of the other exchange are not in the answer."""
  perp = await venue.perp_exchange('perp')
  names = ['BTC/USD-PERP', 'EUR/USD', 'btcusd-perp']
  assert set(await perp.tickers(names)) == {'BTC/USD-PERP'}
  assert set(await perp.perp_stats(names)) == {'BTC/USD-PERP'}


async def test_no_names_need_no_request(venue: BitstampMarket, fake: Fake):
  """An empty selection is answered at once."""
  perp = await venue.perp_exchange('perp')
  assert await perp.tickers([]) == {}
  assert await perp.perp_stats([]) == {}
  assert fake.market.requests == []


async def test_perp_stats_fields(venue: BitstampMarket):
  """Index, mark and base-unit open interest; the funding fields stay `None`."""
  perp = await venue.perp_exchange('perp')
  assert await perp.perp_stats(['BTC/USD-PERP']) == {'BTC/USD-PERP': BTC_STATS}


async def test_a_missing_index_raises_only_when_named(
  venue: BitstampMarket, fake: Fake
):
  """One perpetual without an index price does not fail the read of all of them."""
  drop_index(fake, 'EUR/USD-PERP')
  perp = await venue.perp_exchange('perp')
  assert await perp.perp_stats() == {'BTC/USD-PERP': BTC_STATS}
  with pytest.raises(MissingData) as error:
    await perp.perp_stats(['EUR/USD-PERP'])
  assert (error.value.market_id, error.value.field) == ('EUR/USD-PERP', 'index')


async def test_ttl_shares_one_request(venue: BitstampMarket, fake: Fake):
  """Both exchanges' tickers and the stats come from one reply while it is fresh."""
  spot, perp = await venue.exchange('spot'), await venue.perp_exchange('perp')
  await asyncio.gather(spot.tickers(ttl=MINUTE), perp.tickers(ttl=MINUTE))
  await perp.perp_stats(ttl=MINUTE)
  await spot.tickers(ttl=MINUTE)
  assert operations(fake) == ['markets', 'tickers']


async def test_no_ttl_asks_afresh(venue: BitstampMarket, fake: Fake):
  """Without a `ttl` every read is a request."""
  perp = await venue.perp_exchange('perp')
  await perp.tickers()
  await perp.perp_stats()
  assert operations(fake) == ['markets', 'tickers', 'tickers']


async def test_a_failed_read_is_not_kept(venue: BitstampMarket, fake: Fake):
  """Client errors become the SDK's, and the next call asks again."""
  fake.market.errors = [None, ClientNetworkError('dropped')]
  spot = await venue.exchange('spot')
  with pytest.raises(NetworkError):
    await spot.tickers(ttl=MINUTE)
  assert 'BTC/USD' in await spot.tickers(ttl=MINUTE)


async def test_index(venue: BitstampMarket, fake: Fake):
  """The index price comes from the market's own ticker, asked by symbol."""
  assert await venue.index('perp:BTC/USD-PERP') == Decimal('46811.206666666665')
  assert fake.market.requests[-1] == ('ticker', {'market_symbol': 'btcusd-perp'})


async def test_index_missing(venue: BitstampMarket, fake: Fake):
  """A ticker without an index price raises rather than giving another price."""
  fake.market.ticker_row.pop('index_price', None)
  with pytest.raises(MissingData) as error:
    await venue.index('perp:BTC/USD-PERP')
  assert (error.value.market_id, error.value.field) == ('BTC/USD-PERP', 'index')
