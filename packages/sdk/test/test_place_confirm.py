"""`place_order(..., confirm=...)`: wait for a placed order to be final, with its total fill."""

from typing_extensions import Any, ClassVar, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
import asyncio

import pytest

from tribulnation.sdk import NetworkError, OrderRejected
from tribulnation.sdk.impl.accounts import VenueId
from tribulnation.sdk.market import (
  Market,
  Order,
  OrderResponse,
  OrderState,
  Settings,
)
from tribulnation.sdk.market.market import place_on

FAST = timedelta(milliseconds=60)
"""A timeout far above the fakes' poll delays."""
SHORT = timedelta(milliseconds=20)
IOC: Order = {'type': 'MARKET', 'qty': Decimal('-2'), 'price': Decimal('100')}


def state(*, filled: str, active: bool) -> OrderState:
  """An order state of a sell of 2, with a signed fill."""
  return OrderState(
    id='1',
    price=Decimal('100'),
    qty=Decimal('-2'),
    filled_qty=Decimal(filled),
    active=active,
  )


class Stub(Market):
  """The abstract surface every fake leaves unimplemented."""

  CONFIRM_FIRST_POLL: ClassVar[timedelta] = timedelta(milliseconds=1)
  CONFIRM_MAX_POLL: ClassVar[timedelta] = timedelta(milliseconds=4)

  @property
  def market_id(self) -> str:
    return 'BTC-USD'

  @property
  def exchange_id(self) -> str:
    return 'perp'

  @property
  def venue_id(self) -> VenueId:
    return 'hyperliquid'

  @property
  def account_id(self) -> str:
    return 'fake'

  async def depth(self, *, levels: int | None = None, settings: Any = {}) -> Any:
    raise NotImplementedError

  def depth_stream(self, **kwargs: Any) -> Any:
    raise NotImplementedError

  async def rules(self, *, refetch: bool = False) -> Any:
    raise NotImplementedError

  def candles(self, interval: Any, start: datetime, end: datetime) -> Any:
    raise NotImplementedError

  async def open_orders(self) -> Sequence[OrderState]:
    return []

  def trades_history(self, start: datetime, end: datetime) -> Any:
    raise NotImplementedError

  def trades_stream(self, **kwargs: Any) -> Any:
    raise NotImplementedError

  async def cancel_order(self, id: str, *, settings: Any = {}) -> Any:
    raise NotImplementedError


@dataclass(eq=False)
class FakeMarket(Stub):
  """A venue whose placement answers `reply` and whose `query_order` plays a script.

  Each read takes the next script entry (an `OrderState`, `None` for an order the venue
  does not know yet, or an exception to raise); the last entry repeats.
  """

  reply: OrderResponse = field(
    default_factory=lambda: OrderResponse(id='1', details={'status': 'ack'})
  )
  script: list[OrderState | None | Exception] = field(
    default_factory=list[OrderState | None | Exception]
  )
  final: bool = False
  """What `placement_final` declares."""
  polls: int = 0
  refuse: dict[Decimal, Exception] = field(default_factory=dict[Decimal, Exception])
  """What `place_order` raises, per order price."""

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    if (error := self.refuse.get(Decimal(order['price']))) is not None:
      raise error
    return await self.confirm_order(
      order, self.reply, settings=settings, timeout=confirm
    )

  def placement_final(
    self, order: Order, response: OrderResponse, *, settings: Settings
  ) -> bool:
    return self.final

  async def query_order(self, id: str) -> OrderState | None:
    entry = self.script[min(self.polls, len(self.script) - 1)] if self.script else None
    self.polls += 1
    if isinstance(entry, Exception):
      raise entry
    return entry


async def test_without_confirm_the_reply_is_returned_as_is():
  market = FakeMarket(script=[state(filled='-2', active=False)])

  assert await market.place_order(IOC) is market.reply
  assert market.polls == 0


async def test_a_final_reply_confirms_without_a_read():
  reply = OrderResponse(id='1', details={'status': 'filled'}, filled_qty=Decimal('2'))
  market = FakeMarket(reply=reply, final=True)

  assert await market.place_order(IOC, confirm=FAST) is reply
  assert market.polls == 0


async def test_a_final_declaration_without_a_fill_polls():
  market = FakeMarket(final=True, script=[state(filled='0', active=False)])

  assert (await market.place_order(IOC, confirm=FAST)).filled_qty == 0
  assert market.polls == 1


async def test_a_non_final_reply_with_a_fill_is_not_read_as_final():
  """A fill on a reply the venue does not declare final (an ACK with 0) is polled."""
  reply = OrderResponse(id='1', details={'status': 'NEW'}, filled_qty=Decimal('0'))
  market = FakeMarket(
    reply=reply,
    script=[state(filled='-1', active=True), state(filled='-1.5', active=False)],
  )

  confirmed = await market.place_order(IOC, confirm=FAST)

  assert confirmed == OrderResponse(
    id='1', details={'status': 'NEW'}, filled_qty=Decimal('1.5')
  )
  assert market.polls == 2


async def test_unknown_orders_and_failed_reads_keep_polling():
  """`None` is venue lag, and a failed read, even a bug, is not an answer either."""
  market = FakeMarket(
    script=[
      None,
      NetworkError('reset'),
      KeyError('status'),
      state(filled='-0.5', active=False),
    ]
  )

  assert (await market.place_order(IOC, confirm=FAST)).filled_qty == Decimal('0.5')
  assert market.polls == 4


@pytest.mark.parametrize(
  'script',
  [[None], [state(filled='-1', active=True)], [NetworkError('down')]],
)
async def test_not_final_in_time_returns_the_reply_without_a_fill(
  script: list[OrderState | None | Exception],
):
  """Unknown, still active or unreadable at the deadline: the order, with no fill."""
  reply = OrderResponse(id='1', details={'status': 'NEW'}, filled_qty=Decimal('0'))
  market = FakeMarket(reply=reply, script=script)

  response = await market.place_order(IOC, confirm=SHORT)

  assert response == OrderResponse(id='1', details={'status': 'NEW'})
  assert market.polls >= 2


@dataclass(eq=False)
class HangingMarket(FakeMarket):
  """A venue whose order reads never answer."""

  async def query_order(self, id: str) -> OrderState | None:
    await asyncio.sleep(60)


async def test_a_hanging_read_does_not_outlast_the_timeout():
  loop = asyncio.get_running_loop()
  start = loop.time()

  response = await HangingMarket().place_order(IOC, confirm=SHORT)

  assert response.filled_qty is None
  assert loop.time() - start < 1


async def test_place_orders_confirms_each_placed_order():
  market = FakeMarket(
    script=[state(filled='-2', active=False)],
    refuse={Decimal('99'): OrderRejected('would cross')},
  )
  refused: Order = {'type': 'MARKET', 'qty': Decimal('1'), 'price': Decimal('99')}

  first, second = await market.place_orders([IOC, refused], confirm=FAST)

  assert isinstance(first, OrderResponse) and first.filled_qty == 2
  assert isinstance(second, OrderRejected)


@dataclass(eq=False)
class Unconfirming(Stub):
  """A venue without `confirm`: it keeps `place_order(order, *, settings)`."""

  async def place_order(
    self, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    return OrderResponse(id='1')

  async def query_order(self, id: str) -> OrderState | None:
    return None


@dataclass(eq=False)
class OpenOrdersOnly(FakeMarket):
  """A venue with `confirm` that keeps the default `query_order` (open orders only)."""

  query_order = Market.query_order


@pytest.mark.parametrize('market', [Unconfirming(), OpenOrdersOnly()])
async def test_confirm_on_a_market_that_cannot_is_refused_before_placing(
  market: Market,
):
  assert not market.confirms_orders()

  with pytest.raises(NotImplementedError):
    await place_on(market, IOC, settings={}, confirm=FAST)
  with pytest.raises(NotImplementedError):
    await market.place_orders([IOC], confirm=FAST)

  assert (await place_on(market, IOC, settings={}, confirm=None)).id == '1'
  assert len(await market.place_orders([IOC])) == 1


def test_confirming_markets_say_so():
  assert FakeMarket().confirms_orders()
