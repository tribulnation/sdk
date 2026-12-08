"""`place_order(..., confirm=...)` on a Bitget UTA perpetual and spot-margin pair,
against the fake venue in `conftest.py`.

Bitget's placement answers only the order ID; an immediate order is read back once
(`order-info`). A done read-back is final, so confirm adds no request; otherwise it
polls `order-info` until the order is done.
"""

from typing_extensions import TYPE_CHECKING, Literal, Sequence
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest

from tribulnation.sdk.core import OrderRejected
from tribulnation.sdk.market import Order, OrderResponse, Settings
from tribulnation.bitget.market import MarginMarket
from tribulnation.bitget.market.perp_market import PerpMarket

if TYPE_CHECKING:
  from conftest import FakeBitget, FakeMargin

WAIT = timedelta(seconds=5)
"""A confirmation timeout far above the stubs' answers."""
IOC: Settings = {'bitget': {'time_in_force': 'ioc'}}
Lag = Literal['down', 'unknown', 'new']
"""One lagging `order-info` answer: a dropped connection, Bitget's not-found code
`25204`, or the order still `new` with nothing executed."""


def infos(fake: 'FakeBitget') -> int:
  """How many `order-info` requests the fake answered."""
  return sum(e == 'trade/order-info' for _, e, _ in fake.requests)


def lag(fake: 'FakeBitget', script: Sequence[Lag]):
  """Make `order-info` answer `script` first, one entry per request, then the truth."""
  answer = fake.order_info
  pending = list(script)

  def order_info(id: str) -> httpx.Response:
    """The next scripted answer, else the order as it is."""
    match pending.pop(0) if pending else None:
      case 'down':
        raise httpx.ConnectError('connection reset')
      case 'unknown':
        return fake.error('25204', 'Order does not exist')
      case 'new':
        return fake.answer(
          {**fake.orders[id].info(), 'orderStatus': 'new', 'cumExecQty': '0'}
        )
      case None:
        return answer(id)

  fake.order_info = order_info  # type: ignore[method-assign]


async def test_a_done_read_back_confirms_without_another_request(
  fake: 'FakeBitget', market: PerpMarket
):
  """The hedger's IOC: the placement's read-back is final, so it is the answer."""
  fake.depth = Decimal(1000)
  r = await market.place_order(
    {'type': 'LIMIT', 'qty': Decimal(-2500), 'price': Decimal('0.0024')},
    settings=IOC,
    confirm=WAIT,
  )
  assert r.filled_qty == 1000
  assert infos(fake) == 1


async def test_an_ioc_that_misses_confirms_nothing_filled(
  fake: 'FakeBitget', market: PerpMarket
):
  """An IOC with nothing to match is cancelled by Bitget, not refused: a confirmed 0."""
  r = await market.place_order(
    {'type': 'MARKET', 'qty': Decimal(2500), 'price': Decimal('0.0023')},
    confirm=WAIT,
  )
  assert r.filled_qty == 0 and infos(fake) == 1


@pytest.mark.parametrize(
  'script',
  [['new', 'new'], ['unknown', 'unknown'], ['down', 'unknown', 'new']],
)
async def test_a_lagging_read_back_is_polled_until_done(
  fake: 'FakeBitget', market: PerpMarket, script: list[Lag]
):
  """A read-back that is not done (still `new`, not yet known, or failed) leaves the
  fill to polling, which reports the done order's unsigned fill."""
  lag(fake, script)
  r = await market.place_order(
    {'type': 'LIMIT', 'qty': Decimal(-2500), 'price': Decimal('0.0024')},
    settings=IOC,
    confirm=WAIT,
  )
  assert r.filled_qty == 2500
  assert infos(fake) == len(script) + 1
  assert fake.position == -2500


async def test_a_resting_order_times_out_without_a_fill(
  fake: 'FakeBitget', market: PerpMarket
):
  """A resting post-only is never done: confirm returns it with no fill."""
  response = await market.place_order(
    {'type': 'POST_ONLY', 'qty': Decimal(2500), 'price': Decimal('0.0020')},
    confirm=timedelta(milliseconds=200),
  )
  assert response.filled_qty is None
  assert response.id in fake.orders
  assert response.details['orderId'] == response.id
  assert fake.orders[response.id].status == 'new'
  assert infos(fake) >= 2


async def test_a_refusal_stays_order_rejected(fake: 'FakeBitget', market: PerpMarket):
  """A definitive refusal places nothing and is raised as before."""
  fake.reject_code = '43012'
  with pytest.raises(OrderRejected):
    await market.place_order(
      {'type': 'MARKET', 'qty': Decimal(2500), 'price': Decimal('0.0025')},
      confirm=WAIT,
    )
  assert infos(fake) == 0


async def test_a_margin_ioc_confirms_from_its_read_back(
  margin_fake: 'FakeMargin', margin: MarginMarket
):
  """Spot-margin orders share the perpetuals' placement, read-back and confirmation."""
  margin_fake.lit.free = Decimal(10)
  r = await margin.place_order(
    {'type': 'MARKET', 'qty': Decimal(-4), 'price': Decimal('2.2900')},
    confirm=WAIT,
  )
  assert r.filled_qty == 4
  assert infos(margin_fake) == 1


def test_placement_final_follows_the_time_in_force(market: PerpMarket):
  """Only an `ioc`/`fok` placement is read back, so only its fill is final."""
  response = OrderResponse(id='1001', filled_qty=Decimal(1))
  limit: Order = {'type': 'LIMIT', 'qty': Decimal(1), 'price': Decimal(1)}
  taker: Order = {'type': 'MARKET', 'qty': Decimal(1), 'price': Decimal(1)}
  assert market.placement_final(limit, response, settings=IOC)
  assert not market.placement_final(limit, response, settings={})
  assert market.placement_final(taker, response, settings={})
