"""Trading a Bitget UTA spot pair end to end against a fake unified pool.

Spot orders spend only the coins the pool owns, quantities are in the base coin on both
sides, and the fee is taken from the coin each fill delivers.
"""

from typing_extensions import TYPE_CHECKING, Any, AsyncIterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from tribulnation.bitget.market import SpotExchange, SpotMarket
from tribulnation.sdk.core import OrderNotFound, OrderRejected, Subscription
from tribulnation.sdk.market import Order, Settings

if TYPE_CHECKING:
  from conftest import FakeSpot

PAIR = 'LITUSDT'
REST_BUY: Order = {'type': 'POST_ONLY', 'qty': Decimal(10), 'price': Decimal('2.20')}


def bodies(fake: 'FakeSpot') -> list[dict[str, Any]]:
  """The bodies of every `place-order` request so far."""
  return [p for _, e, p in fake.requests if e == 'trade/place-order']


async def test_a_market_buy_is_an_ioc_limit_in_base_units(
  spot_fake: 'FakeSpot', spot: SpotMarket
):
  """Bitget reads the `qty` of its own market buys as quote; the adapter never sends
  one, so 10 buys 10 LIT, and the fee comes out of them."""
  r = await spot.place_order(
    {'type': 'MARKET', 'qty': Decimal(10), 'price': Decimal('2.31')}
  )
  [body] = bodies(spot_fake)
  assert body['category'] == 'SPOT' and body['qty'] == '10'
  assert body['orderType'] == 'limit' and body['timeInForce'] == 'ioc'
  assert r.filled_qty == 10
  balances = await spot.balances()
  assert balances.base.total == balances.base.free == Decimal('9.99')
  assert balances.quote.total == Decimal(1000) - 10 * Decimal('2.31')


async def test_post_only_rests_locks_its_quote_and_cancels(
  spot_fake: 'FakeSpot', spot: SpotMarket
):
  """A resting buy shows in the open orders and as locked quote until cancelled."""
  r = await spot.place_order(REST_BUY)
  assert r.filled_qty is None and bodies(spot_fake)[0]['timeInForce'] == 'post_only'
  [listed] = await spot.open_orders()
  assert (listed.id, listed.qty, listed.active) == (r.id, 10, True)
  quote = (await spot.balances()).quote
  assert quote.total == 1000 and quote.free == 978
  await spot.cancel_order(r.id)
  assert not await spot.open_orders()
  assert (await spot.balances()).quote.free == 1000
  state = await spot.query_order(r.id)
  assert state is not None and not state.active and state.filled_qty == 0


async def test_a_sell_spends_owned_coins_and_never_borrows(
  spot_fake: 'FakeSpot', spot: SpotMarket
):
  """Selling more than the pool owns is refused; what it owns sells."""
  spot_fake.lit.free = Decimal(4)
  order: Order = {'type': 'MARKET', 'qty': Decimal(-10), 'price': Decimal('2.29')}
  with pytest.raises(OrderRejected):
    await spot.place_order(order)
  r = await spot.place_order({**order, 'qty': Decimal(-4)})
  assert r.filled_qty == 4
  assert spot_fake.lit.debt == 0
  assert (await spot.balances()).base.total == 0


async def test_confirm_reports_the_final_fill(spot_fake: 'FakeSpot', spot: SpotMarket):
  """An IOC the book fills in part confirms the part, not the size."""
  spot_fake.depth = Decimal(3)
  r = await spot.place_order(
    {'type': 'MARKET', 'qty': Decimal(10), 'price': Decimal('2.31')},
    confirm=timedelta(seconds=1),
  )
  assert r.filled_qty == 3


async def test_replace_modifies_an_unfilled_order_in_place(
  spot_fake: 'FakeSpot', spot: SpotMarket
):
  """Same side and time in force, nothing filled: one `modify-order`, same ID."""
  r = await spot.place_order(REST_BUY)
  new = await spot.replace_order(
    r.id, {'type': 'POST_ONLY', 'qty': Decimal(5), 'price': Decimal('2.10')}
  )
  assert new.id == r.id and len(bodies(spot_fake)) == 1
  [listed] = await spot.open_orders()
  assert (listed.price, listed.qty) == (Decimal('2.10'), 5)
  assert (await spot.balances()).quote.free == Decimal('989.5')


async def test_replace_sends_plain_digits(spot_fake: 'FakeSpot', spot: SpotMarket):
  """The SDK's rounding helpers normalize 200 to `2E+2`; Bitget is sent `200`."""
  r = await spot.place_order(REST_BUY)
  await spot.replace_order(
    r.id, {'type': 'POST_ONLY', 'qty': Decimal('2E+2'), 'price': Decimal('2.10')}
  )
  [modify] = [p for _, e, p in spot_fake.requests if e == 'trade/modify-order']
  assert modify['qty'] == '200'


async def test_replace_under_another_client_order_id_places_anew(
  spot_fake: 'FakeSpot', spot: SpotMarket
):
  """A modified order keeps its client order ID, and fills are matched by it: the same
  ID modifies in place, a different one cancels and places."""
  r = await spot.place_order({**REST_BUY, 'client_order_id': 'aa'})
  same = await spot.replace_order(r.id, {**REST_BUY, 'client_order_id': 'aa'})
  assert same.id == r.id and len(bodies(spot_fake)) == 1
  new = await spot.replace_order(r.id, {**REST_BUY, 'client_order_id': 'bb'})
  assert new.id != r.id and bodies(spot_fake)[1]['clientOid'] == 'bb'
  assert [o.id for o in await spot.open_orders()] == [new.id]


async def test_replace_with_the_other_side_cancels_and_places(
  spot_fake: 'FakeSpot', spot: SpotMarket
):
  """A modify cannot change the side, so the order is replaced by a new one."""
  spot_fake.lit.free = Decimal(5)
  r = await spot.place_order(REST_BUY)
  new = await spot.replace_order(
    r.id, {'type': 'POST_ONLY', 'qty': Decimal(-5), 'price': Decimal('2.40')}
  )
  assert not any(e == 'trade/modify-order' for _, e, _ in spot_fake.requests)
  [listed] = await spot.open_orders()
  assert listed.id == new.id != r.id and listed.qty == -5


async def test_cancel_open_orders_uses_the_spot_category(
  spot_fake: 'FakeSpot', spot: SpotMarket
):
  """Cancel-all is scoped to `SPOT`; with nothing open it is a no-op."""
  await spot.place_order(REST_BUY)
  await spot.place_order(REST_BUY)
  await spot.cancel_open_orders()
  [params] = [p for _, e, p in spot_fake.requests if e == 'trade/cancel-symbol-order']
  assert params['category'] == 'SPOT' and params['symbol'] == PAIR
  assert not await spot.open_orders()
  assert (await spot.cancel_open_orders()) == {'list': []}


async def test_unknown_orders_are_not_found(spot: SpotMarket):
  """Cancelling raises; querying answers nothing."""
  with pytest.raises(OrderNotFound):
    await spot.cancel_order('1')
  assert await spot.query_order('1') is None


async def test_reduce_only_is_refused_before_anything_is_sent(
  spot_fake: 'FakeSpot', spot: SpotMarket
):
  """Spot has no position to reduce, and Bitget takes no such flag there."""
  settings: Settings = {'bitget': {'reduce_only': True}}
  with pytest.raises(NotImplementedError):
    await spot.place_order(REST_BUY, settings=settings)
  assert not bodies(spot_fake)


@pytest.mark.parametrize('qty', [Decimal(5), Decimal(-5)])
async def test_replacing_with_reduce_only_leaves_the_order_resting(
  spot_fake: 'FakeSpot', spot: SpotMarket, qty: Decimal
):
  """Refused before the resting order is modified or cancelled."""
  r = await spot.place_order(REST_BUY)
  with pytest.raises(NotImplementedError):
    await spot.replace_order(
      r.id, {**REST_BUY, 'qty': qty}, settings={'bitget': {'reduce_only': True}}
    )
  [listed] = await spot.open_orders()
  assert (listed.id, listed.qty) == (r.id, 10)


async def test_a_classic_account_is_refused(
  spot_fake: 'FakeSpot', classic_spot: SpotMarket
):
  """Classic accounts read spot but do not trade it, and nothing is sent."""
  with pytest.raises(NotImplementedError):
    await classic_spot.place_order(REST_BUY)
  with pytest.raises(NotImplementedError):
    await classic_spot.cancel_order('1')
  with pytest.raises(NotImplementedError):
    await classic_spot.cancel_open_orders()
  assert not spot_fake.requests


async def test_balances_own_what_a_margin_short_owes(
  spot_fake: 'FakeSpot', spot: SpotMarket
):
  """A borrowed-and-sold coin is owed, not owned: spot reads 0, never the debt."""
  spot_fake.lit.debt = Decimal(10)
  base = (await spot.balances()).base
  assert base.total == base.free == 0


async def test_classic_balances_are_the_spot_wallet(classic_spot: SpotMarket):
  """Classic reads its own wallet: frozen and locked coins are owned, not free."""
  balances = await classic_spot.balances()
  assert balances.base.total == 8 and balances.base.free == 5
  assert balances.quote.total == balances.quote.free == 0


async def test_a_ttl_shares_one_balances_read(spot_fake: 'FakeSpot', spot: SpotMarket):
  """Every spot market and the exchange share one read within `ttl`; without it, each
  call asks Bitget."""
  exchange = SpotExchange(account=spot.account, cache=spot.cache)
  ttl = timedelta(minutes=1)
  await spot.balances(ttl=ttl)
  await exchange.balance('USDT', ttl=ttl)
  reads = [e for _, e, _ in spot_fake.requests if e == 'account/assets']
  assert len(reads) == 1
  await spot.balances()
  reads = [e for _, e, _ in spot_fake.requests if e == 'account/assets']
  assert len(reads) == 2


async def test_collateral_ids_name_the_two_coins(spot: SpotMarket):
  """Each side of the pair is its own bucket, resolved by the exchange's `balance`."""
  ids = await spot.collateral_ids()
  assert (ids.base, ids.quote) == ('bg:spot:LIT', 'bg:spot:USDT')
  exchange = SpotExchange(account=spot.account, cache=spot.cache)
  assert (await exchange.balance('USDT')).total == 1000
  assert (await exchange.balance('BTC')).total == 0


def fill_push(category: str, symbol: str, qty: str) -> dict[str, Any]:
  """One UTA `fill` channel row: a buy, its fee charged in the coin bought."""
  return {
    'category': category,
    'symbol': symbol,
    'orderId': '1',
    'clientOid': 'mine',
    'execId': f'{category}-{symbol}',
    'execPrice': Decimal('2.32'),
    'execQty': Decimal(qty),
    'side': 'buy',
    'tradeScope': 'maker',
    'execTime': datetime(2026, 12, 25, tzinfo=timezone.utc),
    'feeDetail': [{'feeCoin': 'LIT', 'fee': Decimal('0.01')}],
  }


async def test_the_fill_stream_keeps_this_pairs_spot_fills_only(spot: SpotMarket):
  """The account-wide channel is narrowed to category `spot` and this symbol: the
  margin fills of the same pair are not this market's."""
  pushes = [
    fill_push('margin', PAIR, '1'),
    fill_push('spot', 'BTCUSDT', '2'),
    fill_push('usdt-futures', PAIR, '3'),
    fill_push('spot', PAIR, '10'),
  ]

  async def subscribe():
    async def rows() -> AsyncIterator[Any]:
      for p in pushes:
        yield p

    async def unsubscribe():
      pass

    return rows(), unsubscribe

  spot.cache.uta_fills = Subscription.of(subscribe)
  async with spot.trades_stream() as trades:
    async for trade in trades:
      assert trade.qty == 10 and trade.maker
      assert (trade.order_id, trade.client_order_id) == ('1', 'mine')
      assert trade.fee is not None
      assert (trade.fee.asset, trade.fee.amount) == ('LIT', Decimal('0.01'))
      break


def test_order_ids_are_generated_like_the_other_markets(spot: SpotMarket):
  """32 hex characters, fresh each time."""
  a, b = spot.random_client_order_id(), spot.random_client_order_id()
  assert a != b and len(a) == 32 and int(a, 16) >= 0
