"""`place_order(..., confirm=...)`: Nado replies with the digest alone, so confirmation
reads the archive."""

from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_core.exceptions import BadRequest as ClientBadRequest
from typed_nado import order_appendix

from tribulnation.nado.core import Shared
from tribulnation.nado.market.markets import NadoPerpMarket
from tribulnation.sdk import OrderRejected
from tribulnation.sdk.market import Order

from .conftest import SENDER, X18, Fake

DIGEST = '0x' + 'cd' * 32
WAIT = timedelta(seconds=5)
"""A confirmation timeout far above the stubs' answers."""
SHORT = timedelta(milliseconds=300)
"""A timeout the stubs never answer within."""
SELL: Order = {'type': 'MARKET', 'qty': '-0.003', 'price': '30000'}
LIMIT: Order = {'type': 'LIMIT', 'qty': '0.003', 'price': '30000'}


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch):
  """Poll every few milliseconds, so tests take no time."""
  monkeypatch.setattr(NadoPerpMarket, 'CONFIRM_FIRST_POLL', timedelta(milliseconds=5))
  monkeypatch.setattr(NadoPerpMarket, 'CONFIRM_MAX_POLL', timedelta(milliseconds=20))


def archived(amount: int, filled: int, type: Any = 'ioc') -> Any:
  """An archive row of a BTC-PERP order of `amount`, `filled` of it filled (x1e18)."""
  return {
    'digest': DIGEST,
    'subaccount': SENDER,
    'product_id': 2,
    'amount': str(amount),
    'price_x18': str(30000 * X18),
    'appendix': str(order_appendix(type)),
    'base_filled': str(filled),
  }


class Venue:
  """The fake's placement, book and archive: the archive answers `rows` in turn (the
  last repeated), the book `book` (`None`: not on the book)."""

  def __init__(
    self, fake: Fake, rows: list[list[Any]], book: Any = None, refuse: bool = False
  ):
    self.reads: list[str] = []

    async def place_order(**request: Any) -> Any:
      if refuse:
        raise ClientBadRequest(2056, 'IOC did not cross', {'error_code': 2056})
      return {'digest': DIGEST}

    async def place_orders(requests: list[Any]) -> Any:
      return [{'digest': DIGEST, 'error': None}, {'digest': None, 'error': 'refused'}]

    async def order(product_id: int, *, digest: str) -> Any:
      self.reads.append('book')
      if book is None:
        raise ClientBadRequest(2020, 'not found', {})
      return book

    async def orders(*, digests: list[str]) -> Any:
      self.reads.append('archive')
      return {'orders': rows.pop(0) if len(rows) > 1 else rows[0]}

    fake.gateway.place_order = place_order
    fake.gateway.place_orders = place_orders
    fake.gateway.order = order
    fake.archive.orders = orders


def btc(shared: Shared) -> NadoPerpMarket:
  """BTC-PERP over `shared`."""
  return NadoPerpMarket(shared=shared, symbol='BTC-PERP', product_id=2)


async def test_nado_confirms_orders(shared: Shared):
  """`place_order` takes `confirm` and `query_order` sees finished orders."""
  assert btc(shared).confirms_orders()


async def test_a_market_order_waits_out_archive_lag(shared: Shared, fake: Fake):
  """Not archived yet is not "filled 0": the archive is polled until it lists the
  order, whose fill comes back unsigned; the book is never read."""
  venue = Venue(fake, [[], [], [archived(-3 * X18 // 1000, -2 * X18 // 1000)]])

  r = await btc(shared).place_order(SELL, confirm=WAIT)

  assert r.id == DIGEST
  assert r.filled_qty == Decimal('0.002')
  assert venue.reads == ['archive'] * 3


async def test_a_market_order_never_archived_gives_no_fill(shared: Shared, fake: Fake):
  """An order the archive never lists confirms nothing: `filled_qty` stays `None`."""
  Venue(fake, [[]])

  r = await btc(shared).place_order(SELL, confirm=SHORT)

  assert r.id == DIGEST and r.filled_qty is None


async def test_an_ioc_that_crossed_nothing_is_still_rejected(
  shared: Shared, fake: Fake
):
  """`2056` is a refusal before anything is polled."""
  venue = Venue(fake, [[]], refuse=True)

  with pytest.raises(OrderRejected):
    await btc(shared).place_order(SELL, confirm=WAIT)
  assert venue.reads == []


async def test_without_confirm_nothing_is_read(shared: Shared, fake: Fake):
  """No `confirm`, no reads and no fill, as before."""
  venue = Venue(fake, [[archived(X18, X18)]])

  r = await btc(shared).place_order(SELL)

  assert r.filled_qty is None and venue.reads == []


async def test_a_resting_order_is_read_on_the_book(shared: Shared, fake: Fake):
  """A `LIMIT` order on the book is active, not final: it waits out `confirm`."""
  book: Any = {
    'sender': SENDER,
    'digest': DIGEST,
    'price_x18': 30000 * X18,
    'amount': 3 * X18 // 1000,
    'unfilled_amount': 3 * X18 // 1000,
  }
  venue = Venue(fake, [[]], book=book)

  r = await btc(shared).place_order(LIMIT, confirm=SHORT)

  assert r.filled_qty is None
  assert set(venue.reads) == {'book'}


async def test_a_resting_order_partly_archived_is_not_final(shared: Shared, fake: Fake):
  """Off the book with a partial fill archived, a resting order may have filled more
  than the archive has indexed: no fill is confirmed. Fully filled, it is final."""
  partial = archived(3 * X18 // 1000, X18 // 1000, type='default')
  Venue(fake, [[partial]])
  r = await btc(shared).place_order(LIMIT, confirm=SHORT)
  assert r.filled_qty is None

  full = archived(3 * X18 // 1000, 3 * X18 // 1000, type='default')
  Venue(fake, [[partial], [full]])
  r = await btc(shared).place_order(LIMIT, confirm=WAIT)
  assert r.filled_qty == Decimal('0.003')


async def test_a_limit_ioc_partly_filled_is_final(shared: Shared, fake: Fake):
  """A `LIMIT` order signed IOC (`time_in_force`) never rested: its archive row, read
  after the book, is its total fill."""
  venue = Venue(fake, [[archived(3 * X18 // 1000, X18 // 1000)]])

  r = await btc(shared).place_order(
    LIMIT, settings={'nado': {'time_in_force': 'ioc'}}, confirm=WAIT
  )

  assert r.filled_qty == Decimal('0.001')
  assert venue.reads == ['book', 'archive']


async def test_place_orders_confirms_each_placed_order(shared: Shared, fake: Fake):
  """`place_orders` takes `confirm`: placed orders are confirmed, refused ones stay
  their error."""
  Venue(fake, [[archived(-3 * X18 // 1000, -3 * X18 // 1000)]])

  out = await btc(shared).place_orders([SELL, SELL], confirm=WAIT)

  assert getattr(out[0], 'filled_qty') == Decimal('0.003')
  assert isinstance(out[1], OrderRejected)
