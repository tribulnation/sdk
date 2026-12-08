"""The `time_in_force` setting, placement replies already done, and lookups of a
just-placed order the venue does not know yet."""

from decimal import Decimal

import pytest

from tribulnation.evedex.market import orders
from tribulnation.evedex.market.markets import EvedexPerpMarket
from tribulnation.sdk.core import OrderRejected
from tribulnation.sdk.market import Order, Settings

from .conftest import BUY_ID, Fake, order

IOC: Settings = {'evedex': {'time_in_force': 'IOC'}}
BUY: Order = {'type': 'LIMIT', 'qty': '6', 'price': '0.95'}


def market(fake: Fake) -> EvedexPerpMarket:
  """XRPUSD over the fake client."""
  return EvedexPerpMarket(shared=fake.shared(), name='XRPUSD')


def placements(fake: Fake) -> list[dict[str, object]]:
  """The keyword arguments of every `place_limit` call."""
  return [kwargs for name, kwargs in fake.calls if name == 'place_limit']


def lookups(fake: Fake) -> int:
  """How many `orders.get` calls were made."""
  return sum(name == 'get' for name, _ in fake.calls)


@pytest.mark.parametrize('tif', ['GTC', 'IOC', 'FOK', 'DAY'])
async def test_limit_orders_carry_the_time_in_force(fake: Fake, tif: str):
  """A `LIMIT` order is sent with the setting's time in force; other venues' keys are
  ignored, and without the setting the venue's default (GTC) applies."""
  m = market(fake)
  settings: Settings = {'evedex': {'time_in_force': tif}, 'aster': {}}  # pyright: ignore[reportAssignmentType]
  await m.place_order(BUY, settings=settings)
  await m.place_order(BUY, settings={'aster': {'time_in_force': 'IOC'}})
  with_tif, without = placements(fake)
  assert with_tif['time_in_force'] == tif
  assert without['time_in_force'] is None


async def test_time_in_force_is_for_limit_orders_only(fake: Fake):
  """`MARKET` (already an IOC limit) and `POST_ONLY` refuse the setting unsent."""
  m = market(fake)
  with pytest.raises(ValueError):
    await m.place_order({'type': 'MARKET', 'qty': '6', 'price': '0.95'}, settings=IOC)
  with pytest.raises(NotImplementedError):
    await m.place_order(
      {'type': 'POST_ONLY', 'qty': '6', 'price': '0.95'}, settings=IOC
    )
  assert placements(fake) == []


async def test_an_accepted_ioc_reports_no_fill_yet(fake: Fake):
  """The usual reply, `NEW`: the order has not executed, so the fill is unknown."""
  response = await market(fake).place_order(BUY, settings=IOC)
  assert response.id == BUY_ID and response.filled_qty is None


async def test_a_reply_already_done_reports_its_fill(fake: Fake):
  """A reply showing the order done gives its fill, unsigned even for a sell: whole, or
  the part an IOC filled before the rest was cancelled."""
  m = market(fake)
  fake.placed = order(id=BUY_ID, side='BUY', status='FILLED')
  assert (await m.place_order(BUY, settings=IOC)).filled_qty == Decimal('6')
  fake.placed = order(status='CANCELLED', unFilledQuantity=Decimal('2.5'))
  sell: Order = {'type': 'LIMIT', 'qty': '-6', 'price': '0.95'}
  assert (await m.place_order(sell, settings=IOC)).filled_qty == Decimal('3.5')


@pytest.mark.parametrize('status', ['CANCELLED', 'EXPIRED'])
async def test_a_reply_done_with_nothing_filled_is_a_rejection(fake: Fake, status: str):
  """An IOC that found nothing at its price and already shows done raises
  `OrderRejected`: nothing filled and nothing rests."""
  fake.placed = order(id=BUY_ID, side='BUY', status=status, unFilledQuantity=Decimal(6))
  with pytest.raises(OrderRejected):
    await market(fake).place_order(BUY, settings=IOC)


async def test_a_just_placed_order_is_looked_up_until_it_shows(fake: Fake):
  """The venue does not know an order for a moment after accepting it: the lookup asks
  again instead of answering `None`, and reads the IOC's final state."""
  m = market(fake)
  await m.place_order(BUY, settings=IOC)
  fake.orders = [
    order(id=BUY_ID, side='BUY', status='CANCELLED', unFilledQuantity=Decimal('2'))
  ]
  fake.unseen = 2
  state = await m.query_order(BUY_ID)
  assert state is not None and not state.active
  assert state.filled_qty == Decimal('4') and state.qty == Decimal('6')
  assert lookups(fake) == 3


async def test_an_order_placed_elsewhere_or_long_ago_is_unknown_at_once(
  fake: Fake, monkeypatch: pytest.MonkeyPatch
):
  """Only orders this client placed within `UNSEEN_FOR` are waited for: an unknown id
  is `None` after one lookup, and so is a placed order once the window has passed."""
  m = market(fake)
  fake.unseen = 1
  assert await m.query_order(BUY_ID) is None
  assert lookups(fake) == 1
  monkeypatch.setattr('tribulnation.evedex.core.UNSEEN_FOR', 0.0)
  await m.place_order(BUY, settings=IOC)
  fake.unseen = 1
  assert await m.query_order(BUY_ID) is None
  assert lookups(fake) == 2


async def test_a_lookup_gives_up_when_the_window_passes(
  fake: Fake, monkeypatch: pytest.MonkeyPatch
):
  """A placed order the venue never shows is `None` once `UNSEEN_FOR` has passed."""
  monkeypatch.setattr('tribulnation.evedex.core.UNSEEN_FOR', 0.12)
  monkeypatch.setattr(orders, 'LOOKUP_RETRY', 0.05)
  m = market(fake)
  await m.place_order(BUY, settings=IOC)
  fake.unseen = 1000
  assert await m.query_order(BUY_ID) is None
  assert 2 <= lookups(fake) <= 4


async def test_an_ioc_replacement_is_never_amended_in_place(fake: Fake):
  """The venue's amend keeps the order's time in force, so a replacement asking for
  another one cancels, then places; `GTC` still amends."""
  m = market(fake)
  await m.replace_order(BUY_ID, BUY, settings=IOC)
  assert [
    n for n, _ in fake.calls if n in ('cancel', 'place_limit', 'replace_limit')
  ] == [
    'cancel',
    'place_limit',
  ]
  assert placements(fake)[0]['time_in_force'] == 'IOC'
  fake.calls.clear()
  await m.replace_order(BUY_ID, BUY, settings={'evedex': {'time_in_force': 'GTC'}})
  await m.replace_orders([(BUY_ID, BUY)], settings=IOC)
  names = [n for n, _ in fake.calls if n in ('cancel', 'place_limit', 'replace_limit')]
  assert names == ['replace_limit', 'cancel', 'place_limit']
