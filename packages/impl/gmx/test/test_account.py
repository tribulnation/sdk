"""Account reads: from the wallet's address alone."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from tribulnation.gmx import GMXMarket
from tribulnation.gmx.core import Shared
from tribulnation.gmx.market.markets import GMXPerpMarket
from tribulnation.sdk.core import AuthError, LeverageNotSet
from tribulnation.sdk.market import Trade

from .conftest import ETH, PEPE, Venue, eth_row
from .wallet import (
  ETH_MARKET,
  KEY,
  OWNER,
  PRICE,
  USD,
  WETH,
  PendingOrder,
  Position,
  Wallet,
  key_of,
)

NOW = datetime.now(timezone.utc)
DAY = timedelta(days=1)


@pytest.mark.parametrize(
  ('is_long', 'size', 'entry'),
  [(True, Decimal('0.05'), 80 / Decimal('0.06')), (False, Decimal('-0.05'), 2000)],
)
async def test_the_entry_price_is_that_of_the_fills(
  trader: GMXPerpMarket, wallet: Wallet, is_long: bool, size: Decimal, entry: Decimal
):
  """GMX keeps the price impact of the opens apart, with its sign for the trader."""
  wallet.positions = [
    Position(is_long=is_long, usd=80 * USD, tokens=5 * 10**16, impact=10**16)
  ]
  position = await trader.perp_position()
  assert (position.size, position.entry_price) == (size, entry)
  assert (await trader.position()).size == size


async def test_no_position_is_flat(trader: GMXPerpMarket, wallet: Wallet):
  """Also with one on another market."""
  wallet.positions = [Position(market=WETH, usd=USD, tokens=1)]
  assert (await trader.perp_position()).size == 0


@pytest.mark.parametrize('other', [{'is_long': False}, {'collateral_token': WETH}])
async def test_positions_the_sdk_cannot_say_are_refused(
  trader: GMXPerpMarket, wallet: Wallet, other: dict[str, object]
):
  """Both sides at once, or another collateral."""
  second = Position(usd=USD, tokens=1)
  second.is_long = other.get('is_long') is not False
  second.collateral_token = str(other.get('collateral_token', second.collateral_token))
  wallet.positions = [Position(usd=USD, tokens=1), second]
  with pytest.raises(NotImplementedError):
    await trader.perp_position()


async def test_the_collateral_is_what_gmx_may_take(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet
):
  """The smaller of the balance and the approval."""
  wallet.usdc, wallet.allowance = 100_000_000, 34_000_000
  async with venue.market(address=OWNER) as gmx:
    pool = await gmx.perp.perp_collateral()
    assert (pool.equity, pool.free_collateral) == (34, 34)
    with pytest.raises(NotImplementedError, match='its own collateral'):
      await gmx.perp.perp_collateral(ETH)
  assert await trader.collateral_id() == 'gmx:arbitrum-usdc'
  # 2 x 2 USDC for fees; then a fifth and the position fee of each dollar.
  assert await trader.available_notional() == 30 / Decimal('0.2006')


async def test_fees_are_the_higher_rate(trader: GMXPerpMarket):
  """An order may pay either."""
  fees = await trader.fees()
  assert (fees.taker_buy, fees.maker_sell) == (Decimal('0.0006'), Decimal('0.0006'))


async def test_leverage_is_kept_by_this_client(trader: GMXPerpMarket, gmx: GMXMarket):
  """GMX has no setting. Its own maximum of 200 is that of its contracts here."""
  assert await trader.leverage() == 5
  other = await gmx.perp.market(ETH)
  with pytest.raises(LeverageNotSet):
    await other.leverage()
  await other.set_leverage(Decimal(200))
  for leverage in ('200.1', '0', 'NaN'):
    with pytest.raises(ValueError, match='up to 200.00'):
      await other.set_leverage(Decimal(leverage))
  with pytest.raises(LeverageNotSet):
    await (await gmx.perp.market(PEPE)).available_notional()


async def test_account_reads_need_an_address(eth: GMXPerpMarket):
  """Market data does not."""
  with pytest.raises(AuthError, match='address'):
    await eth.perp_position()


async def test_an_address_of_another_wallet_is_refused():
  """The key decides."""
  assert Shared.new(private_key=KEY, address=OWNER.lower()).address == OWNER
  with pytest.raises(ValueError, match='not 0x82aF'):
    Shared.new(private_key=KEY, address=WETH)


def fill(
  wallet: Wallet,
  *,
  type: int = 2,
  is_long: bool = True,
  market: str = ETH_MARKET,
  token: str | None = None,
  path: list[str] | None = None,
):
  """Show an executed order of 0.01 ETH."""
  order = PendingOrder(
    key=key_of(len(wallet.events) + 1), type=type, usd=16 * USD, market=market
  )
  order.is_long = is_long
  order.collateral_token = token or order.collateral_token
  wallet.event(order, 'OrderExecuted', tokens=10**16)
  wallet.events[-1]['swapPath'] = path or []


@pytest.mark.parametrize(
  ('type', 'is_long', 'qty'),
  [(2, True, 1), (3, False, -1), (4, True, -1), (6, False, 1), (7, True, -1)],
)
async def test_fills(
  trader: GMXPerpMarket, wallet: Wallet, type: int, is_long: bool, qty: int
):
  """Opens, closes and a liquidation, at the fill price, with the position fee less the
  discount."""
  fill(wallet, type=type, is_long=is_long)
  (trade,) = await trader.trades_history(NOW - DAY, NOW + DAY)
  assert (trade.qty, trade.price) == (qty * Decimal('0.01'), 1600)
  assert (trade.fee, trade.maker) == (
    Trade.Fee(amount=Decimal('0.015'), asset='USDC'),
    False,
  )
  assert trade.order_id == key_of(1)


async def test_fills_of_other_collateral_are_left_out(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet
):
  """The position's collateral counts: an open can pay with WETH that is swapped to USDC."""
  fill(wallet, token=WETH)
  fill(wallet, token=WETH, path=[ETH_MARKET.lower()])
  fill(wallet, path=[ETH_MARKET])
  fill(wallet, type=4, path=[ETH_MARKET])
  fill(wallet, market=WETH)
  trades = await trader.trades_history(NOW - DAY, NOW + DAY)
  assert [trade.order_id for trade in trades] == [key_of(4), key_of(2)]
  async with venue.market(address=OWNER) as gmx:
    everywhere = await gmx.perp.trades_history(None, NOW - DAY, NOW + DAY)
    assert [trade.market_id for trade in everywhere] == [ETH, ETH]
    assert len(await gmx.perp.trades_history(ETH, NOW - DAY, NOW + DAY)) == 2


async def test_fills_of_a_market_gmx_does_not_list(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet
):
  """An error, and not an empty history."""
  fill(wallet)
  venue.answers['GET /v1/markets'].remove(eth_row(venue.answers['GET /v1/markets']))
  trader.shared.reads.forget('markets')
  trader.shared.reads.forget('rows')
  with pytest.raises(ValueError, match='has no market'):
    await trader.trades_history(NOW - DAY, NOW + DAY)


async def test_the_trades_stream_has_each_new_fill_once(
  venue: Venue, trader: GMXPerpMarket, wallet: Wallet
):
  """Not the ones from before, and none is lost while GMX does not answer."""
  fill(wallet)
  async with trader.trades_stream() as trades:
    stream = aiter(trades)
    fill(wallet)
    assert (await anext(stream)).order_id == key_of(2)
    venue.failing['GET /v1/trades'] = 503
    asked = len(venue.requests('GET /v1/trades'))
    fill(wallet)
    fill(wallet, is_long=False)
    while len(venue.requests('GET /v1/trades')) < asked + 2:
      await asyncio.sleep(0.005)
    del venue.failing['GET /v1/trades']
    assert [(await anext(stream)).order_id for _ in range(2)] == [key_of(3), key_of(4)]


async def test_orders_on_the_chain(trader: GMXPerpMarket, wallet: Wallet):
  """Resting ones and waiting ones, at their trigger. A stop larger than the position takes
  all of it. Swaps are nobody's position."""
  wallet.positions = [Position(usd=80 * USD, tokens=5 * 10**16)]
  half = PRICE // 2
  wallet.orders = [
    PendingOrder(key=key_of(1), type=3, usd=8 * USD, trigger=half),
    PendingOrder(key=key_of(2), type=6, usd=2**256 - 1, trigger=half, acceptable=0),
    PendingOrder(key=key_of(3), type=2, usd=16 * USD, is_long=False),
    PendingOrder(key=key_of(4), type=1, usd=16 * USD),
    PendingOrder(key=key_of(5), type=5, usd=16 * USD, is_long=False),
  ]
  orders = {order.id: order for order in await trader.open_orders()}
  assert {id: (order.price, order.qty) for id, order in orders.items()} == {
    key_of(1): (800, Decimal('0.01')),
    key_of(2): (800, Decimal('-0.05')),
    key_of(3): (1600, Decimal('-0.01')),
    key_of(5): (1600, 0),
  }
  # Whether the indexer has them yet or not.
  assert await trader.query_order(key_of(1)) == orders[key_of(1)]
  wallet.event(wallet.orders[1], 'OrderCreated')
  assert await trader.query_order(key_of(2)) == orders[key_of(2)]
  assert await trader.query_order(key_of(9)) is None


@pytest.mark.parametrize(
  ('type', 'usd', 'qty'),
  [(3, 8 * USD, '0.01'), (6, 8 * USD, '0'), (6, 2**256 - 1, '0')],
)
async def test_a_cancelled_order_made_elsewhere(
  trader: GMXPerpMarket, wallet: Wallet, type: int, usd: int, qty: str
):
  """The size of one that reduces is not made up from its USD."""
  resting = PendingOrder(key=key_of(1), type=type, usd=usd, trigger=PRICE // 2)
  wallet.event(resting, 'OrderCreated')
  wallet.event(resting, 'OrderCancelled')
  state = await trader.query_order(key_of(1))
  assert state is not None
  assert (state.active, state.qty, state.filled_qty) == (False, Decimal(qty), 0)


async def test_an_order_just_placed_is_known(trader: GMXPerpMarket, wallet: Wallet):
  """It filled, and the indexer does not say so yet: active, not `None`."""
  wallet.keeper = 'waits'
  placed = await trader.place_order({'type': 'MARKET', 'qty': '0.05', 'price': 1616})
  filled = wallet.orders.pop()
  created, wallet.events = wallet.events, []
  state = await trader.query_order(placed.id)
  assert state is not None
  assert (state.active, state.qty, state.price) == (True, Decimal('0.05'), 1616)
  wallet.events = created
  wallet.event(filled, 'OrderExecuted', tokens=49 * 10**15)
  state = await trader.query_order(placed.id)
  assert state is not None
  assert (state.active, state.qty, state.price) == (False, Decimal('0.05'), 1616)
  assert state.filled_qty == Decimal('0.049')
