"""`margin()`: what the sub-account can order, the states it refuses, and its requests."""

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from typing_extensions import Any, Callable, cast

from typed_extended import Extended
from tribulnation.extended.core import Shared
from tribulnation.extended.market.markets import ExtendedPerpMarket
from tribulnation.sdk.core import NotSupported

D = Decimal
ETH = 'ETH-USD'
TTL = timedelta(seconds=5)


def perp(name: str) -> dict[str, Any]:
  """A market at a mark of 100: positions up to 50 000 and orders up to 20 000 at 10x."""
  return {
    'name': name,
    'type': 'PERPETUAL',
    'status': 'ACTIVE',
    'isOffHours': False,
    'marketStats': {'markPrice': D(100), 'openInterest': D(1000)},
    'tradingConfig': {
      'maxMarketOrderValue': D(20_000),
      'maxLimitOrderValue': D(80_000),
      'limitPriceCap': D('0.05'),
      'maxPositionValue': D(50_000),
      'openInterestLimit': D(1_000_000),
      'riskFactorConfig': [{'upperBound': D(50_000), 'riskFactor': D('0.1')}],
    },
  }


def order(side: str, qty: str, **fields: Any) -> dict[str, Any]:
  """An open limit order on `ETH-USD`, at the mark."""
  row: dict[str, Any] = {
    'market': ETH,
    'type': 'LIMIT',
    'side': side,
    'qty': D(qty),
    'price': D(100),
  }
  return {**row, **fields}


@dataclass
class Venue:
  """The client endpoints the reads reach, recording each request."""

  market: dict[str, Any] = field(default_factory=lambda: perp(ETH))
  balance: dict[str, Any] | None = field(
    default_factory=lambda: {
      'equity': D(1100),
      'availableForTrade': D(1000),
      'initialMargin': D(100),
      'marginRatio': D('0.05'),
      'leverage': D(1),
    }
  )
  positions: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
  orders: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
  requests: list[str] = field(default_factory=list[str])

  def hold(self, size: str):
    """Hold a signed position on `ETH-USD`, worth its size at the mark."""
    qty = D(size)
    self.positions = [
      {
        'market': ETH,
        'side': 'LONG' if qty > 0 else 'SHORT',
        'size': abs(qty),
        'value': abs(qty) * 100,
        'openPrice': D(100),
      }
    ]

  def perp(self, *names: str) -> list[ExtendedPerpMarket]:
    """Markets of one sub-account over these endpoints."""

    def endpoint(name: str, answer: Callable[[], Any]) -> Any:
      """An endpoint of the whole account: it takes no market."""

      async def call() -> Any:
        """Record the request, then answer after a pause."""
        self.requests.append(name)
        await asyncio.sleep(0)
        return answer()

      return call

    client = SimpleNamespace(
      info=SimpleNamespace(
        markets=endpoint('markets', lambda: [self.market, perp('BTC-USD')])
      ),
      account=SimpleNamespace(
        balance=endpoint('balance', lambda: self.balance),
        positions=endpoint('positions', lambda: self.positions),
        open_orders=endpoint('orders', lambda: self.orders),
        leverage=endpoint(
          'leverage',
          lambda: [{'market': m, 'leverage': D(10)} for m in (ETH, 'BTC-USD')],
        ),
      ),
    )
    shared = Shared(client=cast(Extended, client))
    return [ExtendedPerpMarket(shared=shared, name=n) for n in names or (ETH,)]


def cost(side: str, qty: Decimal, price: Decimal, net: Decimal) -> Decimal:
  """The venue's documented cost of an order at 10x and a mark of 100, `net` being the
  position (docs, "Perpetual Order Cost")."""
  if side == 'buy':
    margin = price * (qty + min(D(0), 2 * net)) / 10
    return max(D(0), margin + max(D(0), qty * (price - 100)))
  else:
    margin = price * (qty - max(D(0), 2 * net)) / 10
    return max(D(0), margin + max(D(0), qty * (100 - price)))


async def test_figures_when_flat():
  """1000 free at 10x opens 100 at the mark; beyond it, the loss is paid as well."""
  venue = Venue()
  (market,) = venue.perp()
  margin = await market.margin()
  assert margin.funding.collateral_id == 'extended:perp'
  assert (margin.funding.equity, margin.funding.free_collateral) == (1100, 1000)
  assert (margin.leverage, margin.mark, margin.counted_position) == (10, 100, 0)
  assert margin.maintenance_ratio == D('0.05')
  assert margin.available_qty('buy', D(100), D(0)) == 100
  assert margin.available_qty('sell', D(100), D(0)) == 100
  assert margin.available_qty('buy', D(105), D(0)) == pytest.approx(D(1000) / D('15.5'))
  assert margin.available_qty('sell', D(95), D(0)) == pytest.approx(D(1000) / D(15))


@pytest.mark.parametrize('size', ['20', '-20', '0'])
@pytest.mark.parametrize('side', ['buy', 'sell'])
@pytest.mark.parametrize('price', ['96', '100', '104'])
async def test_never_costs_more_than_the_venue_lets(size: str, side: Any, price: str):
  """The most it offers fits the venue's own cost formula, turning around included."""
  venue = Venue()
  if D(size):
    venue.hold(size)
  (market,) = venue.perp()
  margin = await market.margin()
  qty = margin.available_qty(side, D(price), D(size))
  assert qty > 0
  assert cost(side, qty, D(price), D(size)) <= 1000


async def test_close_and_turn_around():
  """With nothing free, a long only closes; with 1000 free, it also opens 100 short."""
  venue = Venue()
  venue.hold('20')
  assert venue.balance is not None
  (market,) = venue.perp()
  margin = await market.margin()
  assert margin.available_qty('sell', D(100), D(20)) == 120
  assert margin.available_qty('buy', D(100), D(20)) == 100
  venue.balance['availableForTrade'] = D(0)
  margin = await market.margin()
  assert margin.available_qty('sell', D(100), D(20)) == 20
  assert margin.available_qty('buy', D(100), D(20)) == 0


async def test_open_orders_use_the_position_limit():
  """An order of every type takes its value off its own side only, at the mark or above;
  its filled part, other markets and spot do not count."""
  venue = Venue()
  venue.orders = [
    order('BUY', '250', price=D(90), filledQty=D(50)),
    order('BUY', '100', price=D(150)),
    order('BUY', '100', type='TPSL', price=None),
    order('BUY', '500', market='BTC-USD'),
  ]
  (market,) = venue.perp()
  margin = await market.margin()
  # 50 000 less 200 x 100, 100 x 150 and 100 x 100.
  assert margin.limits.long == 5_000
  assert margin.limits.short == 20_000
  assert margin.available_qty('buy', D(100), D(0)) == 50
  assert (await market.remaining_position_limit()).long == 50_000
  venue.orders = [order('SELL', '600')]
  margin = await market.margin()
  assert (margin.limits.long, margin.limits.short) == (20_000, 0)


async def test_one_order_is_worth_at_most_the_order_cap():
  """The smaller of the two caps, of which turning around first uses what it closes, at the
  highest price a buy may have."""
  venue = Venue()
  assert venue.balance is not None
  venue.balance['availableForTrade'] = D(100_000)
  (market,) = venue.perp()
  assert (await market.margin()).available_qty('buy', D(100), D(0)) == 200
  venue.hold('-50')
  margin = await market.margin()
  assert margin.limits.long == 14_750
  assert margin.available_qty('buy', D(105), D(-50)) * 105 <= 20_000
  assert margin.available_qty('sell', D(100), D(-50)) == 200
  venue.hold('50')
  margin = await market.margin()
  assert margin.limits.short == 14_750
  assert margin.available_qty('sell', D(105), D(50)) * 105 <= 20_000
  venue.hold('-50')
  venue.market['tradingConfig']['maxLimitOrderValue'] = D(10_000)
  assert (await market.margin()).available_qty('buy', D(100), D(-50)) == D('97.5')


@pytest.mark.parametrize('status', ['REDUCE_ONLY', 'REDUCE_ONLY_OI', 'PRELISTED'])
async def test_refuses_a_market_that_only_reduces(status: str):
  """Its orders must be reduce-only, so an ordinary closing order is refused."""
  venue = Venue()
  venue.market['status'] = status
  with pytest.raises(NotSupported, match='every order'):
    await venue.perp()[0].margin()


async def test_refuses_a_market_out_of_hours_or_without_a_mark():
  """Neither can size an order."""
  venue = Venue()
  venue.market['isOffHours'] = True
  with pytest.raises(NotSupported, match='every order'):
    await venue.perp()[0].margin()
  venue = Venue()
  venue.market['marketStats']['markPrice'] = D(0)
  with pytest.raises(NotSupported, match='mark price'):
    await venue.perp()[0].margin()


async def test_refuses_an_account_that_can_only_reduce():
  """Below zero available, or above a 66% margin ratio, ordinary orders are refused."""
  venue = Venue()
  assert venue.balance is not None
  venue.balance['availableForTrade'] = D('-0.01')
  with pytest.raises(NotSupported, match='negative'):
    await venue.perp()[0].margin()
  venue.balance.update(availableForTrade=D(0), marginRatio=D('0.661'))
  with pytest.raises(NotSupported, match='margin call'):
    await venue.perp()[0].margin()
  venue.balance['marginRatio'] = D('0.66')
  await venue.perp()[0].margin()


async def test_refuses_a_position_one_order_cannot_close():
  """Its closing part alone is worth more than one order may be."""
  venue = Venue()
  venue.hold('190')
  await venue.perp()[0].margin()
  venue.hold('191')
  with pytest.raises(NotSupported, match='one order'):
    await venue.perp()[0].margin()


async def test_setting_the_leverage_reads_the_balance_again():
  """A lower leverage raises what a held position takes of the available balance."""
  venue = Venue()
  venue.hold('50')
  (market,) = venue.perp()
  await market.margin(ttl=TTL)

  async def update_leverage(market: str, *, leverage: Decimal) -> dict[str, Any]:
    """Halve the leverage of a position worth 5 000 at 10x."""
    assert venue.balance is not None
    venue.balance = {**venue.balance, 'availableForTrade': D(500)}
    return {}

  account: Any = market.shared.client.account
  account.update_leverage = update_leverage
  await market.set_leverage(D(5))
  assert (await market.margin(ttl=TTL)).funding.free_collateral == 500


async def test_an_empty_account_can_order_nothing():
  """The venue has no balance for it."""
  venue = Venue(balance=None)
  margin = await venue.perp()[0].margin()
  assert margin.available_qty('buy', D(100), D(0)) == 0


EVERY = ['balance', 'leverage', 'markets', 'orders', 'positions']


@pytest.mark.parametrize('ttl', [None, TTL])
async def test_one_market_sends_five_requests(ttl: timedelta | None):
  """Each account-wide read once, the position first."""
  venue = Venue()
  (market,) = venue.perp()
  await market.margin(ttl=ttl)
  assert venue.requests[0] == 'positions'
  assert sorted(venue.requests) == EVERY


async def test_markets_share_the_requests_of_one_ttl():
  """Two markets send no more than one; without a `ttl` each asks for itself."""
  venue = Venue()
  markets = venue.perp(ETH, 'BTC-USD')
  await asyncio.gather(*(m.margin(ttl=TTL) for m in markets))
  assert sorted(venue.requests) == EVERY
  venue.requests.clear()
  await asyncio.gather(*(m.margin() for m in markets))
  assert sorted(venue.requests) == sorted(EVERY * 2)


async def test_existing_reads_ask_afresh_without_a_ttl():
  """`position`, `collateral` and `leverage` share with a `ttl` only."""
  venue = Venue()
  venue.hold('-3')
  (market,) = venue.perp()
  for _ in range(2):
    assert (await market.position()).size == -3
    assert (await market.collateral()).free_collateral == 1000
    assert await market.leverage() == 10
  assert sorted(venue.requests) == sorted(['balance', 'leverage', 'positions'] * 2)
  await market.position(ttl=TTL)
  await market.collateral(ttl=TTL)
  assert len(venue.requests) == 6
