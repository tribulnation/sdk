"""Spot fees and balances."""

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest

from tribulnation.bitstamp import BitstampMarket
from tribulnation.sdk.market import Balance, Fees, SpotBalances

from .conftest import Fake

MINUTE = timedelta(minutes=1)
NOTHING = Balance(total=Decimal(0), free=Decimal(0))
BTC = Balance(total=Decimal('0.5'), free=Decimal('0.4'))
USD = Balance(total=Decimal(1000), free=Decimal(900))


async def test_fees_are_fractions(venue: BitstampMarket, fake: Fake):
  """Bitstamp's `0.400` is 0.4%; a rebate stays negative."""
  market = await venue.market('spot:BTC/USD')
  assert await market.fees() == Fees.symmetric(
    maker=Decimal('0.003'), taker=Decimal('0.004')
  )
  fake.private.trading_fees['fees']['maker'] = Decimal('-0.01')
  assert await market.fees() == Fees.symmetric(
    maker=Decimal('-0.0001'), taker=Decimal('0.004')
  )
  assert fake.private.requests == [('trading_fee', {'market_symbol': 'btcusd'})] * 2


@pytest.mark.parametrize('upper', [False, True])
async def test_balances_in_either_case(venue: BitstampMarket, fake: Fake, upper: bool):
  """Assets are upper case, however Bitstamp spells its currencies."""
  if upper:
    for row in fake.private.balances:
      row['currency'] = row['currency'].upper()
  spot = await venue.spot_exchange('spot')
  market = await venue.spot_market('spot:BTC/USD')
  assert await spot.balance('BTC') == BTC
  assert await market.balances() == SpotBalances(base=BTC, quote=USD)
  assert await market.delta() == Decimal('0.5')


async def test_a_currency_without_a_row_is_zero(venue: BitstampMarket):
  """An asset that Bitstamp does not list is not held."""
  spot = await venue.spot_exchange('spot')
  market = await venue.spot_market('spot:EUR/USD')
  assert await spot.balance('EUR') == NOTHING
  assert await market.balances() == SpotBalances(base=NOTHING, quote=USD)


async def test_balance_reads_are_shared_for_their_ttl(
  venue: BitstampMarket, fake: Fake
):
  """One request serves every asset and pair within `ttl`; without it, each asks."""
  spot = await venue.spot_exchange('spot')
  market = await venue.spot_market('spot:BTC/USD')
  await asyncio.gather(spot.balance('BTC', ttl=MINUTE), market.balances(ttl=MINUTE))
  await spot.balance('USD', ttl=MINUTE)
  assert len(fake.private.requested('account_balances')) == 1
  await spot.balance('BTC')
  assert len(fake.private.requested('account_balances')) == 2


def test_credentials_are_not_shown():
  """Neither the key nor the secret is in the venue's repr."""
  shown = repr(BitstampMarket.new(api_key='made-up-key', api_secret='made-up-secret'))
  assert 'made-up' not in shown
