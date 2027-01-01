"""Order lifecycle, account reads and feeds of a Kraken perpetual, against an in-memory
Futures venue (`fake_futures`)."""

from datetime import timedelta
from decimal import Decimal
import asyncio
from typing_extensions import Any, Callable

import pytest

from tribulnation.sdk import (
  ApiError,
  AuthError,
  NetworkError,
  OrderNotFound,
  OrderRejected,
)
from tribulnation.sdk.market import Fees, OrderResponse, Trade
from tribulnation.kraken.market.impl.perp_account import leverage_of
from tribulnation.kraken.market.impl.mixin import Shared
from tribulnation.kraken.market.perp_exchange import PerpExchange
from tribulnation.kraken.market.perp_market import PerpMarket, next_hour

WAIT = timedelta(seconds=5)
"""A confirmation timeout far above the stubs' answers."""
SYMBOL = 'PF_POPCATUSD'
Venue = tuple[Any, Callable[..., PerpMarket]]
"""The `venue` fixture: the fake venue (`conftest.FakeFutures`) and a market factory."""


@pytest.mark.asyncio
async def test_maker_lifecycle(venue: Venue):
  """Post-only rests, is edited in place, fills as maker on the feed, then is gone."""
  fake, market_on = venue
  market = market_on()
  async with market:
    async with market.trades_stream() as trades:
      placed = await market.place_order(
        {
          'type': 'POST_ONLY',
          'qty': Decimal(-1000),
          'price': Decimal('0.0280'),
          'client_order_id': 'mine-1',
        }
      )
      assert placed.filled_qty is None
      assert fake.requests[-1][2]['orderType'] == 'post'
      (open_order,) = await market.open_orders()
      assert (
        open_order.id == placed.id and open_order.qty == -1000 and open_order.active
      )

      edited = await market.replace_order(
        placed.id,
        {'type': 'POST_ONLY', 'qty': Decimal(-800), 'price': Decimal('0.0279')},
      )
      assert edited.id == placed.id
      assert fake.orders[placed.id].price == Decimal('0.0279')
      assert fake.orders[placed.id].size == 800

      fake.fill_maker(placed.id, Decimal(800))
      trade: Trade = await asyncio.wait_for(anext(aiter(trades)), 5)
    assert trade.qty == -800 and trade.maker and trade.order_id == placed.id
    assert trade.client_order_id == 'mine-1'
    assert trade.fee is not None and trade.fee.asset == 'USD'
    state = await market.query_order(placed.id)
    assert state is not None and not state.active and state.filled_qty == -800
    position = await market.perp_position()
    assert position.size == -800 and position.entry_price == Decimal('0.0279')
    with pytest.raises(OrderNotFound):
      await market.cancel_order(placed.id)


@pytest.mark.asyncio
async def test_taker_ioc(venue: Venue):
  """`MARKET` and IOC `LIMIT` report what filled; one that can't fill is rejected."""
  fake, market_on = venue
  market = market_on()
  async with market:
    taken = await market.place_order(
      {'type': 'MARKET', 'qty': Decimal(500), 'price': Decimal('0.0280')}
    )
    assert taken.filled_qty == 500
    assert fake.requests[-1][2]['orderType'] == 'ioc'
    ioc = await market.place_order(
      {'type': 'LIMIT', 'qty': Decimal(-20000), 'price': Decimal('0.0270')},
      settings={'kraken': {'time_in_force': 'ioc'}},
    )
    assert ioc.filled_qty == 10000
    with pytest.raises(OrderRejected):
      await market.place_order(
        {'type': 'MARKET', 'qty': Decimal(10), 'price': Decimal('0.0200')}
      )
    with pytest.raises(OrderRejected):
      await market.place_order(
        {'type': 'POST_ONLY', 'qty': Decimal(10), 'price': Decimal('0.0300')}
      )
    assert (await market.perp_position()).size == 500 - 10000
    assert not await market.open_orders()


@pytest.mark.asyncio
async def test_batches(venue: Venue):
  """Batch placement and cancels answer one result per order."""
  fake, market_on = venue
  market = market_on()
  async with market:
    results = await market.place_orders(
      [
        {'type': 'POST_ONLY', 'qty': Decimal(100), 'price': Decimal('0.0270')},
        {'type': 'POST_ONLY', 'qty': Decimal(100), 'price': Decimal('0.0290')},
        {'type': 'LIMIT', 'qty': Decimal(-100), 'price': Decimal('0.0290')},
      ]
    )
    assert isinstance(results[1], OrderRejected)
    ids = [r.id for r in results if not isinstance(r, Exception)]
    assert len(ids) == 2
    cancelled = await market.cancel_orders([*ids, 'missing'])
    assert cancelled[:2] == ['cancelled', 'cancelled']
    assert isinstance(cancelled[2], OrderNotFound)


def endpoints(fake: Any) -> list[str]:
  """The endpoints the fake venue was asked, in order."""
  return [endpoint for _, endpoint, _ in fake.requests]


@pytest.mark.asyncio
async def test_confirmed_ioc_answers_from_the_placement(venue: Venue):
  """An IOC's `sendStatus` is final: confirm reports its fill with no other request."""
  fake, market_on = venue
  market = market_on()
  async with market:
    taken = await market.place_order(
      {'type': 'MARKET', 'qty': Decimal(500), 'price': Decimal('0.0280')},
      confirm=WAIT,
    )
    assert taken.filled_qty == 500
    partial = await market.place_order(
      {'type': 'LIMIT', 'qty': Decimal(-20000), 'price': Decimal('0.0270')},
      settings={'kraken': {'time_in_force': 'ioc'}},
      confirm=WAIT,
    )
    assert partial.filled_qty == 10000
    assert 'orders/status' not in endpoints(fake)
    with pytest.raises(OrderRejected):
      await market.place_order(
        {'type': 'MARKET', 'qty': Decimal(10), 'price': Decimal('0.0200')},
        confirm=WAIT,
      )


@pytest.mark.asyncio
async def test_confirmed_resting_order_polls_until_final(venue: Venue):
  """A `lmt` that filled in part on arrival is not final: confirm polls
  `orders/status` until it is done, and times out while it rests."""
  fake, market_on = venue
  market = market_on()
  async with market:
    response = await market.place_order(
      {'type': 'LIMIT', 'qty': Decimal(15000), 'price': Decimal('0.0280')},
      confirm=timedelta(milliseconds=200),
    )
    assert response.filled_qty is None
    (resting,) = fake.orders.values()
    assert response.id == resting.id and resting.filled == 10000
    assert 'orders/status' in endpoints(fake)
    await market.cancel_order(resting.id)

    async def fill_later():
      """The rest fills as maker while confirm polls."""
      await asyncio.sleep(0.1)
      (order,) = fake.orders.values()
      fake.fill_maker(order.id, order.size)

    fake.ask = Decimal('0.0300')
    filler = asyncio.create_task(fill_later())
    confirmed = await market.place_order(
      {'type': 'LIMIT', 'qty': Decimal(700), 'price': Decimal('0.0279')},
      confirm=WAIT,
    )
    await filler
    assert confirmed.filled_qty == 700


@pytest.mark.asyncio
async def test_confirmed_batch(venue: Venue):
  """Batched IOCs confirm from the `batchorder` answer; a refusal stays an error."""
  fake, market_on = venue
  market = market_on()
  async with market:
    results = await market.place_orders(
      [
        {'type': 'MARKET', 'qty': Decimal(300), 'price': Decimal('0.0280')},
        {'type': 'MARKET', 'qty': Decimal(-300), 'price': Decimal('0.0300')},
      ],
      confirm=WAIT,
    )
    assert isinstance(results[0], OrderResponse) and results[0].filled_qty == 300
    assert isinstance(results[1], OrderRejected)
    assert 'orders/status' not in endpoints(fake)


@pytest.mark.asyncio
async def test_replace_edits_without_querying(venue: Venue):
  """A known order is edited by ID alone: one `editorder`, no `orders/status`."""
  fake, market_on = venue
  market = market_on()
  async with market:
    placed = await market.place_order(
      {'type': 'POST_ONLY', 'qty': Decimal(100), 'price': Decimal('0.0270')}
    )
    fake.requests.clear()
    edited = await market.replace_order(
      placed.id, {'type': 'POST_ONLY', 'qty': Decimal(60), 'price': Decimal('0.0271')}
    )
    assert edited.id == placed.id and edited.filled_qty == 0
    assert endpoints(fake) == ['editorder']
    assert fake.orders[placed.id].size == 60

  listed = market_on()
  async with listed:
    await listed.open_orders()
    fake.requests.clear()
    await listed.replace_order(
      placed.id, {'type': 'POST_ONLY', 'qty': Decimal(50), 'price': Decimal('0.0272')}
    )
    assert endpoints(fake) == ['editorder']


@pytest.mark.asyncio
async def test_replace_filled_order_places_nothing(venue: Venue):
  """Editing an order that filled raises `OrderNotFound` and sends no new order."""
  fake, market_on = venue
  market = market_on()
  async with market:
    placed = await market.place_order(
      {'type': 'POST_ONLY', 'qty': Decimal(100), 'price': Decimal('0.0270')}
    )
    fake.fill_maker(placed.id, Decimal(100))
    fake.requests.clear()
    with pytest.raises(OrderNotFound):
      await market.replace_order(
        placed.id,
        {'type': 'POST_ONLY', 'qty': Decimal(100), 'price': Decimal('0.0271')},
      )
    assert endpoints(fake) == ['editorder']
    assert not fake.orders


@pytest.mark.asyncio
async def test_replace_unknown_order_places_nothing(venue: Venue):
  """An ID this client never saw is looked up once; gone, it raises `OrderNotFound`."""
  fake, market_on = venue
  market = market_on()
  async with market:
    with pytest.raises(OrderNotFound):
      await market.replace_order(
        'gone', {'type': 'POST_ONLY', 'qty': Decimal(5), 'price': Decimal('0.0270')}
      )
    assert endpoints(fake) == ['orders/status']
    assert not fake.orders


@pytest.mark.asyncio
async def test_replace_refusals(venue: Venue):
  """A crossing post-only edit is rejected (the order is gone); others leave it."""
  fake, market_on = venue
  market = market_on()
  async with market:
    placed = await market.place_order(
      {'type': 'POST_ONLY', 'qty': Decimal(100), 'price': Decimal('0.0270')}
    )
    fake.edit_refusal = 'invalidSize'
    with pytest.raises(ApiError) as refused:
      await market.replace_order(
        placed.id,
        {'type': 'POST_ONLY', 'qty': Decimal(100), 'price': Decimal('0.0271')},
      )
    assert not isinstance(refused, OrderRejected | OrderNotFound)
    assert fake.orders[placed.id].price == Decimal('0.0270')

    fake.edit_refusal = None
    with pytest.raises(OrderRejected):
      await market.replace_order(
        placed.id,
        {'type': 'POST_ONLY', 'qty': Decimal(100), 'price': Decimal('0.0280')},
      )
    assert not fake.orders
    assert 'sendorder' not in endpoints(fake)[1:]


@pytest.mark.asyncio
async def test_replace_other_side_cancels_then_places(venue: Venue):
  """An edit can't flip the side: the order is cancelled and the replacement placed."""
  fake, market_on = venue
  market = market_on()
  async with market:
    placed = await market.place_order(
      {'type': 'POST_ONLY', 'qty': Decimal(100), 'price': Decimal('0.0270')}
    )
    fake.requests.clear()
    flipped = await market.replace_order(
      placed.id, {'type': 'POST_ONLY', 'qty': Decimal(-100), 'price': Decimal('0.0280')}
    )
    assert endpoints(fake) == ['cancelorder', 'sendorder']
    assert flipped.id != placed.id and fake.orders[flipped.id].side == 'sell'


@pytest.mark.asyncio
async def test_replace_with_market_cancels_then_places(venue: Venue):
  """An edit keeps the time in force, so a `MARKET` replacement (never rests) is a
  cancel and a fresh IOC, not an `editorder` that would leave it resting."""
  fake, market_on = venue
  market = market_on()
  async with market:
    placed = await market.place_order(
      {'type': 'POST_ONLY', 'qty': Decimal(100), 'price': Decimal('0.0270')}
    )
    fake.requests.clear()
    replaced = await market.replace_order(
      placed.id, {'type': 'MARKET', 'qty': Decimal(100), 'price': Decimal('0.0278')}
    )
    assert replaced.filled_qty == 100
    assert endpoints(fake) == ['cancelorder', 'sendorder']
    assert fake.requests[-1][2]['orderType'] == 'ioc'
    assert placed.id not in fake.orders and not await market.open_orders()


@pytest.mark.asyncio
async def test_replace_with_ioc_limit_cancels_then_places(venue: Venue):
  """A `LIMIT` sent as `ioc` is immediate too: cancelled and placed, never edited."""
  fake, market_on = venue
  market = market_on()
  async with market:
    placed = await market.place_order(
      {'type': 'POST_ONLY', 'qty': Decimal(100), 'price': Decimal('0.0270')}
    )
    fake.requests.clear()
    await market.replace_order(
      placed.id,
      {'type': 'LIMIT', 'qty': Decimal(100), 'price': Decimal('0.0278')},
      settings={'kraken': {'time_in_force': 'ioc'}},
    )
    assert endpoints(fake) == ['cancelorder', 'sendorder']
    assert fake.requests[-1][2]['orderType'] == 'ioc'
    assert placed.id not in fake.orders


@pytest.mark.asyncio
async def test_replace_with_market_keeps_the_ownership_check(venue: Venue):
  """An ID of another market is not cancelled by a `MARKET` replacement here."""
  fake, market_on = venue
  market = market_on()
  async with market:
    market.perp.remember('elsewhere', symbol='PF_XBTUSD', side='buy')
    fake.requests.clear()
    with pytest.raises(OrderNotFound):
      await market.replace_order(
        'elsewhere',
        {'type': 'MARKET', 'qty': Decimal(100), 'price': Decimal('0.0278')},
      )
    assert endpoints(fake) == ['orders/status']


@pytest.mark.asyncio
async def test_account_reads(venue: Venue):
  """Collateral is the flex pool; leverage the retail margin; fees the first tier."""
  fake, market_on = venue
  market = market_on()
  async with market:
    assert await market.collateral_id() == 'kf:perp'
    collateral = await market.perp_collateral()
    assert collateral.equity == Decimal('1001') and collateral.free_collateral == 976
    assert collateral.margin_mode == 'cross' and collateral.leverage == 0
    assert await market.leverage(ttl=timedelta(minutes=1)) == 20
    # Kraken's fee schedules and volumes no longer reflect what is charged: the
    # first tier, whatever the (stale) schedule and volume say.
    assert await market.fees() == Fees.symmetric(
      maker=Decimal('0.0002'), taker=Decimal('0.0005')
    )
    exchange = PerpExchange(shared=market.shared)
    assert (await exchange.perp_collateral()).equity == 1001
  europa = market_on(schedule='europa')
  async with europa:
    assert await europa.leverage() == 10


@pytest.mark.asyncio
async def test_book_stream(venue: Venue):
  """The feed's snapshot and level updates fold into whole books."""
  fake, market_on = venue
  market = market_on()
  async with market:
    async with market.depth_stream(queue_size=10, overflow='fail') as books:
      stream = aiter(books)
      first = await asyncio.wait_for(anext(stream), 5)
      assert first.best_bid.price == Decimal('0.0276')
      assert first.best_ask.price == Decimal('0.0277')
      await anext(stream)
      last = await asyncio.wait_for(anext(stream), 5)
  assert last.best_ask.price == Decimal('0.0278')
  assert last.best_bid.price == Decimal('0.02765') and last.best_bid.qty == 42


@pytest.mark.asyncio
async def test_reopened_book_waits_for_its_snapshot(venue: Venue):
  """Updates of the closed subscription that arrive late don't fail the new one."""
  _, market_on = venue
  market = market_on()
  async with market:
    for _ in range(3):
      async with market.depth_stream(queue_size=10, overflow='fail') as books:
        first = await asyncio.wait_for(anext(aiter(books)), 5)
      assert first.best_bid.price == Decimal('0.0276')
      assert first.best_ask.price == Decimal('0.0277')


@pytest.mark.asyncio
async def test_a_lost_update_fails_the_stream(venue: Venue):
  """The book no longer matches Kraken's checksum: an error, and not a wrong book."""
  fake, market_on = venue
  del fake.pushes[1]
  market = market_on()
  async with market:
    async with market.depth_stream(queue_size=10, overflow='fail') as books:
      stream = aiter(books)
      await asyncio.wait_for(anext(stream), 5)
      with pytest.raises(NetworkError, match='checksum'):
        await asyncio.wait_for(anext(stream), 5)


@pytest.mark.asyncio
async def test_without_a_spot_key(venue: Venue):
  """Only the fills stream needs it, and says so when it opens."""
  _, market_on = venue
  market = market_on(spot_key=False)
  async with market:
    with pytest.raises(AuthError, match='KRAKEN_API_KEY'):
      async with market.trades_stream():
        pass
    async with market.depth_stream(levels=1) as books:
      book = await asyncio.wait_for(anext(aiter(books)), 5)
      assert len(book.bids) == 1
    placed = await market.place_order(
      {'type': 'POST_ONLY', 'qty': Decimal(100), 'price': Decimal('0.0270')}
    )
    await market.cancel_order(placed.id)


@pytest.mark.asyncio
async def test_the_demo_environment_has_no_streams():
  """An error: the only streams there are would be the live ones."""
  shared = Shared.new(venue='kraken_testnet', public=True)
  market = PerpMarket(shared=shared, symbol=SYMBOL)
  with pytest.raises(NotImplementedError):
    async with market.depth_stream():
      pass


def test_next_hour():
  """Funding settles at the next full hour."""
  from datetime import datetime, timezone

  now = datetime(2026, 11, 16, 10, 59, 59, tzinfo=timezone.utc)
  assert next_hour(now) == datetime(2026, 11, 16, 11, tzinfo=timezone.utc)


def test_schedule_falls_back_to_retail_levels():
  """A platform schedule the instrument doesn't publish falls back to its retail levels."""
  instrument: dict[str, Any] = {
    'symbol': 'PF_IOTXUSD',
    'retailMarginLevels': [
      {'numNonContractUnits': 0, 'initialMargin': 0.1, 'maintenanceMargin': 0.05}
    ],
    'marginSchedules': {
      'dlt': {'retail': [{'initialMargin': 0.5}], 'professional': []}
    },
  }
  assert leverage_of(instrument, [], schedule='europa') == 10  # type: ignore[arg-type]
  assert leverage_of(instrument, [], schedule='dlt') == 2  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_set_leverage_is_not_supported(venue: Venue):
  """Cross leverage comes from the margin schedule; a preference would go isolated.

  The refusal is raised before any request, so no leverage preference is ever sent.
  """
  fake, market_on = venue
  with pytest.raises(NotImplementedError, match='isolated margin'):
    await market_on().set_leverage(Decimal(5))
  assert fake.requests == []
