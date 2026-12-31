"""Margin snapshots: spot has them, less what its open orders spend; perpetuals do not."""

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any
from tribulnation.grvt.core import Shared
from tribulnation.grvt.market.markets import GrvtPerpMarket, GrvtSpotMarket
from tribulnation.sdk.core import MissingData, NotSupported

D = Decimal
TTL = timedelta(seconds=5)
BTC = 'BTC_USDT_Perp'
GRVT = 'GRVT_USDT_SpotSwap'
USDC = 'USDC_USDT_SpotSwap'


def order(
  instrument: str, size: int, price: int | None, *, traded: int | None = None
) -> dict[str, Any]:
  """An open order: a buy when `size` is positive."""
  leg: dict[str, Any] = {
    'instrument': instrument,
    'size': D(abs(size)),
    'is_buying_asset': size > 0,
  }
  if price is not None:
    leg['limit_price'] = D(price)
  return {
    'legs': [leg],
    'state': {'traded_size': None if traded is None else [D(traded)]},
  }


class Account:
  """The spot wallet and its open orders, with the requests sent."""

  def __init__(self, fake: Any):
    self.orders: list[dict[str, Any]] = []
    self.requests: list[Any] = []
    fake.trading.open_orders = self.open_orders
    fake.trading.spot_account_summary = self.wallet

  async def open_orders(self, **filters: Any) -> list[dict[str, Any]]:
    """The open orders."""
    self.requests.append(filters)
    return self.orders

  async def wallet(self) -> dict[str, Any]:
    """100 GRVT and 1000 USDT, of which 90 and 900 can leave."""
    self.requests.append('wallet')
    rows = [('GRVT', 100, 90), ('USDT', 1000, 900)]
    return {
      'spot_balances': [
        {'currency': name, 'balance': D(total), 'available_to_transfer': D(free)}
        for name, total, free in rows
      ]
    }


@pytest.fixture
def account(fake: Any) -> Account:
  """The account of the fake client."""
  return Account(fake)


@pytest.fixture
def owner(fake: Any, make_shared: Any, make_instrument: Any) -> Shared:
  """A perpetual and two spot instruments."""
  spot = [make_instrument(name, kind='SPOT_SWAP') for name in (GRVT, USDC)]
  return make_shared(fake, make_instrument(BTC), *spot)


async def test_spot(owner: Shared, account: Account):
  """Without open orders, what can leave the wallet."""
  margin = await GrvtSpotMarket(shared=owner, instrument=GRVT).margin()
  assert margin.available_qty('buy', D(10), D(0)) == 90
  assert margin.available_qty('sell', D(10), D(200)) == 90
  assert margin.available_qty('sell', D(10), D(1)) == 1
  assert margin.hold(D(90), D(10), D(0)).amount == 900
  assert (margin.quote.equity, margin.base.equity) == (1000, 100)
  assert margin.quote.collateral_id == 'grvt:spot:USDT'


async def test_open_orders_are_taken_off(owner: Shared, account: Account):
  """What is left of every order: buys of any pair spend the quote, sells their base."""
  market = GrvtSpotMarket(shared=owner, instrument=GRVT)
  account.orders = [
    order(GRVT, 20, 10, traded=5),
    order(USDC, 50, 1),
    order(GRVT, -30, 12, traded=10),
    order(USDC, -7, 1),
  ]
  margin = await market.margin()
  assert margin.quote.free_collateral == 900 - 150 - 50
  assert margin.base.free_collateral == 90 - 20
  assert (await market.balances()).quote.free == 900
  account.orders = [order(GRVT, 91, 10)]
  assert (await market.margin()).quote.free_collateral == 0


async def test_a_buy_without_a_price(owner: Shared, account: Account):
  """What it spends is unknown."""
  account.orders = [order(GRVT, 5, None)]
  with pytest.raises(MissingData, match='limit price'):
    await GrvtSpotMarket(shared=owner, instrument=GRVT).margin()


async def test_requests(owner: Shared, account: Account):
  """Two for the markets of an account, the orders first; afresh without a `ttl`."""
  markets = [GrvtSpotMarket(shared=owner, instrument=name) for name in (GRVT, USDC)]
  await asyncio.gather(*(market.margin(ttl=TTL) for market in markets))
  both: list[Any] = [{'kind': ['SPOT_SWAP']}, 'wallet']
  assert account.requests == both
  await markets[0].margin()
  assert account.requests == both * 2


async def test_perpetuals(owner: Shared, account: Account):
  """Refused before any request."""
  with pytest.raises(NotSupported):
    await GrvtPerpMarket(shared=owner, instrument=BTC).margin()
  assert account.requests == []
