"""Spot account reads: fees and balances."""

from datetime import timedelta
from decimal import Decimal

from typing_extensions import Mapping
from tribulnation.sdk.market import Balance, Fees, SpotBalances

from ..core import Shared

NOT_HELD = Balance(total=Decimal(0), free=Decimal(0))


async def fees(shared: Shared, name: str) -> Fees:
  """The account's rates in one market, as fractions: Bitstamp sends percentages."""
  symbol = (await shared.row(name, kind='spot'))['market_symbol']
  reply = await shared.call(lambda: shared.client.account.fees.trading_fee(symbol))
  rates = reply['fees']
  return Fees.symmetric(maker=rates['maker'] / 100, taker=rates['taker'] / 100)


async def held(shared: Shared, *, ttl: timedelta | None) -> Mapping[str, Balance]:
  """Every balance by upper case asset, from one request shared for `ttl`."""
  rows = await shared.reads.read(
    'account_balances',
    lambda: shared.call(shared.client.account.balances.account_balances),
    ttl=ttl,
  )
  return {
    row['currency'].upper(): Balance(total=row['total'], free=row['available'])
    for row in rows
  }


async def balance(shared: Shared, asset: str, *, ttl: timedelta | None) -> Balance:
  """The balance of one asset, zero when not held."""
  return (await held(shared, ttl=ttl)).get(asset, NOT_HELD)


async def balances(shared: Shared, name: str, *, ttl: timedelta | None) -> SpotBalances:
  """The balances of a spot pair's two assets."""
  row = await shared.row(name, kind='spot')
  assets = await held(shared, ttl=ttl)
  return SpotBalances(
    base=assets.get(row['base_currency'], NOT_HELD),
    quote=assets.get(row['counter_currency'], NOT_HELD),
  )
