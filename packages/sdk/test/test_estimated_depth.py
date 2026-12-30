"""`Market.estimated_depth_stream`: what each estimate takes from which feed, and when."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import FrozenInstanceError, dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typing_extensions import Any, AsyncIterable, AsyncIterator, Sequence

from tribulnation.sdk.core import NetworkError, StreamInbox, skipped
from tribulnation.sdk.impl.accounts import VenueId
from tribulnation.sdk.market import Book, Depth, Market, Settings

T0 = datetime(2026, 12, 30, tzinfo=timezone.utc)
Side = Sequence[tuple[str, str]]


@dataclass(frozen=True)
class FeedsMarket(Market):
  """A market whose three feeds, `bbo`, `fast` and `l2`, are pushed by the test."""

  ESTIMATE_FEEDS = (
    {'levels': 1},
    {'settings': {'hyperliquid': {'depth_source': 'fast'}}},
    {'settings': {'hyperliquid': {'depth_source': 'l2'}}},
  )

  feeds: dict[str, StreamInbox[Book]] = field(
    default_factory=dict[str, StreamInbox[Book]]
  )
  """The open feeds."""

  @property
  def market_id(self) -> str:
    return 'BTC'

  @property
  def exchange_id(self) -> str:
    return ''

  @property
  def venue_id(self) -> VenueId:
    return 'hyperliquid'

  @property
  def account_id(self) -> str:
    return 'fake'

  @asynccontextmanager
  async def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: Any = 'latest',
    settings: Settings = {},
  ):
    default = 'bbo' if levels == 1 else 'only'
    source = settings.get('hyperliquid', {}).get('depth_source', default)
    self.feeds[source] = StreamInbox[Book].new(queue_size, overflow)
    inbox = self.feeds[source]
    try:
      yield (book if levels is None else book.limit(levels) async for book in inbox)
    finally:
      del self.feeds[source]

  def push(
    self, source: str, *, bids: Side = (), asks: Side = (), at: float | None = None
  ):
    """Push a book on one feed, `at` seconds after `T0` by the exchange's clock."""
    self.feeds[source].push(
      Book(
        bids=[Book.Entry(Decimal(p), Decimal(q)) for p, q in bids],
        asks=[Book.Entry(Decimal(p), Decimal(q)) for p, q in asks],
        time=None if at is None else T0 + timedelta(seconds=at),
      )
    )

  async def depth(self, *, levels: int | None = None, settings: Any = {}) -> Any:
    raise NotImplementedError

  def candles(self, interval: Any, start: datetime, end: datetime) -> Any:
    raise NotImplementedError

  async def rules(self, *, refetch: bool = False) -> Any:
    raise NotImplementedError

  async def open_orders(self) -> Any:
    raise NotImplementedError

  def trades_history(self, start: datetime, end: datetime) -> Any:
    raise NotImplementedError

  def trades_stream(self, **kwargs: Any) -> Any:
    raise NotImplementedError

  async def position(self) -> Any:
    raise NotImplementedError

  async def collateral(self) -> Any:
    raise NotImplementedError

  async def available_notional(self) -> Any:
    raise NotImplementedError

  async def place_order(
    self, order: Any, *, settings: Any = {}, confirm: timedelta | None = None
  ) -> Any:
    raise NotImplementedError

  async def cancel_order(self, id: str, *, settings: Any = {}) -> Any:
    raise NotImplementedError


@dataclass(frozen=True)
class OneFeedMarket(FeedsMarket):
  """A market with a single feed, as every venue that declares none."""

  ESTIMATE_FEEDS = Market.ESTIMATE_FEEDS


async def settle():
  """Let every pushed book reach the estimate."""
  for _ in range(5):
    await asyncio.sleep(0)


async def newest(depths: AsyncIterable[Depth]) -> Depth:
  """The estimate once every pushed book has been read."""
  await settle()
  async with asyncio.timeout(1):
    return await anext(aiter(depths))


def side(levels: Sequence[Depth.Level]) -> list[tuple[str, str]]:
  """Levels as the strings `push` takes."""
  return [(str(e.price), str(e.qty)) for e in levels]


async def test_older_feeds_continue_the_freshest_top():
  """The freshest top is kept as observed; each older feed adds only what lies beyond,
  moved by the difference between the best prices."""
  market = FeedsMarket()
  async with market.estimated_depth_stream() as depths:
    market.push(
      'l2',
      bids=[('97', '1'), ('95', '9'), ('90', '9')],
      asks=[('98', '1'), ('99', '5'), ('105', '9')],
      at=1,
    )
    market.push(
      'fast', bids=[('99', '2'), ('98', '3')], asks=[('100', '2'), ('101', '3')], at=2
    )
    market.push('bbo', bids=[('100', '4')], asks=[('102', '6')], at=3)
    depth = await newest(depths)
  # fast is moved +1 (bids) and +2 (asks), l2 +3 and +4.
  assert side(depth.bids) == [('100', '4'), ('99', '3'), ('98', '9'), ('93', '9')]
  assert side(depth.asks) == [('102', '6'), ('103', '3'), ('109', '9')]
  assert depth.as_of == T0 + timedelta(seconds=1)


async def test_prices_walk_the_levels_and_never_part_fill():
  """The top's own quantity counts, and a size the levels don't hold has no price."""
  market = OneFeedMarket()
  async with market.estimated_depth_stream() as depths:
    market.push(
      'only', bids=[('99', '1'), ('97', '1')], asks=[('100', '2'), ('103', '1')], at=1
    )
    depth = await newest(depths)
  assert depth.buy_price(qty=Decimal(2)) == 100
  assert depth.buy_price(qty=Decimal(3)) == 101
  assert depth.buy_price(qty=Decimal('3.1')) is None
  assert depth.sell_price(qty=Decimal(2)) == 98
  assert depth.sell_price(qty=Decimal('2.1')) is None
  for qty in (Decimal(0), Decimal(-1)):
    with pytest.raises(ValueError, match='positive'):
      depth.buy_price(qty=qty)


async def test_a_newer_deeper_feed_replaces_the_shallower():
  """A shallow feed older than a deeper one adds nothing, so its age doesn't count."""
  market = FeedsMarket()
  async with market.estimated_depth_stream() as depths:
    market.push('bbo', bids=[('90', '1')], asks=[('91', '1')], at=1)
    market.push(
      'l2', bids=[('50', '1'), ('40', '7')], asks=[('60', '1'), ('70', '7')], at=0
    )
    market.push('fast', bids=[('99', '2')], asks=[('100', '2')], at=5)
    depth = await newest(depths)
    assert side(depth.asks) == [('100', '2'), ('110', '7')]
    market.push('l2', bids=[('98', '1')], asks=[('99', '1')], at=6)
    depth = await newest(depths)
  assert side(depth.asks) == [('99', '1')]
  assert depth.as_of == T0 + timedelta(seconds=6)


async def test_a_lagging_best_bid_and_ask_does_not_replace_a_newer_book():
  """Exchange time decides, not arrival: the late message of the other feed adds nothing."""
  market = FeedsMarket()
  async with market.estimated_depth_stream() as depths:
    market.push('fast', bids=[('99', '1')], asks=[('100', '1'), ('101', '1')], at=5)
    await newest(depths)
    market.push('bbo', bids=[('89', '1')], asks=[('90', '1')], at=3)
    depth = await newest(depths)
  assert side(depth.asks) == [('100', '1'), ('101', '1')]
  assert depth.as_of == T0 + timedelta(seconds=5)


@pytest.mark.parametrize(
  ('stale', 'as_of'),
  [
    pytest.param({}, 9, id='empty'),
    pytest.param({'bids': [('97', '5')], 'asks': [('98', '5')]}, 9, id='overlaps'),
    pytest.param({'asks': [('98', '5'), ('99', '5')]}, 1, id='adds asks only'),
  ],
)
async def test_only_a_feed_that_added_a_level_dates_the_estimate(
  stale: dict[str, Side], as_of: float
):
  """A stale deeper book that is empty or only overlaps doesn't make the estimate old."""
  market = FeedsMarket()
  async with market.estimated_depth_stream() as depths:
    market.push('l2', **stale, at=1)
    market.push('bbo', bids=[('99', '1')], asks=[('100', '1')], at=9)
    depth = await newest(depths)
  assert depth.bids == (Depth.Level(Decimal(99), Decimal(1)),)
  assert depth.as_of == T0 + timedelta(seconds=as_of)


async def test_an_older_message_of_a_feed_is_ignored():
  """A message that arrives late neither changes the levels nor wakes the reader."""
  market = FeedsMarket()
  async with market.estimated_depth_stream() as depths:
    market.push('bbo', bids=[('99', '1')], asks=[('100', '1')], at=2)
    await newest(depths)
    market.push('bbo', bids=[('10', '1')], asks=[('11', '1')], at=1)
    await settle()
    with pytest.raises(asyncio.TimeoutError):
      async with asyncio.timeout(0.01):
        await anext(aiter(depths))
  assert not market.feeds


async def test_both_sides_come_from_one_message():
  """A top that jumps past the older feeds' other side crosses nothing."""
  market = FeedsMarket()
  async with market.estimated_depth_stream() as depths:
    market.push(
      'fast', bids=[('99', '1'), ('98', '1')], asks=[('100', '1'), ('101', '1')], at=1
    )
    market.push('bbo', bids=[('105', '1')], asks=[('106', '1')], at=2)
    depth = await newest(depths)
  assert side(depth.bids) == [('105', '1'), ('104', '1')]
  assert side(depth.asks) == [('106', '1'), ('107', '1')]


async def test_an_empty_side_is_not_filled_from_an_older_feed():
  """The freshest feed saw nobody selling, so nothing can be bought."""
  market = FeedsMarket()
  async with market.estimated_depth_stream() as depths:
    market.push('fast', bids=[('99', '1')], asks=[('100', '1')], at=1)
    market.push('bbo', bids=[('99', '1')], at=2)
    depth = await newest(depths)
  assert depth.asks == ()
  assert depth.buy_price(qty=Decimal(1)) is None
  assert depth.sell_price(qty=Decimal(1)) == 99


async def test_a_moved_level_never_goes_below_zero():
  """A far bid moved down past zero is dropped."""
  market = FeedsMarket()
  async with market.estimated_depth_stream() as depths:
    market.push(
      'l2', bids=[('9', '1'), ('5', '1'), ('1', '1')], asks=[('10', '1')], at=1
    )
    market.push('bbo', bids=[('7', '1')], asks=[('8', '1')], at=2)
    depth = await newest(depths)
  assert side(depth.bids) == [('7', '1'), ('3', '1')]


async def test_feeds_without_exchange_times_are_ordered_by_arrival():
  """With one untimed feed, arrival orders them all and dates that feed."""
  market = FeedsMarket()
  before = datetime.now(timezone.utc)
  async with market.estimated_depth_stream() as depths:
    market.push('fast', asks=[('100', '1'), ('101', '1')])
    await settle()
    market.push('bbo', asks=[('102', '1')], at=1)
    depth = await newest(depths)
    assert side(depth.asks) == [('102', '1'), ('103', '1')]
    assert depth.as_of == T0 + timedelta(seconds=1)
    market.push('fast', asks=[('104', '1')])
    depth = await newest(depths)
  assert side(depth.asks) == [('104', '1')]
  assert before <= depth.as_of <= datetime.now(timezone.utc)
  assert 0 <= depth.age < 60


async def test_unmoved_levels_are_reused():
  """While a feed is silent and the best prices stay, its levels are the same objects."""
  market = FeedsMarket()
  async with market.estimated_depth_stream() as depths:
    market.push('fast', asks=[('100', '1'), ('101', '1')], at=1)
    market.push('bbo', asks=[('100', '2')], at=2)
    first = await newest(depths)
    market.push('bbo', asks=[('100', '3')], at=3)
    second = await newest(depths)
  assert first.asks[1] is second.asks[1]
  assert [e.qty for e in (first.asks[0], second.asks[0])] == [2, 3]


async def test_a_long_book_is_cut():
  """At most 100 levels per side are read from a feed."""
  market = OneFeedMarket()
  async with market.estimated_depth_stream() as depths:
    market.push('only', asks=[(str(100 + i), '1') for i in range(150)], at=1)
    depth = await newest(depths)
  assert depth.asks[-1].price == 199


async def test_an_estimate_is_immutable():
  """Neither the estimate nor its levels can be changed."""
  market = OneFeedMarket()
  async with market.estimated_depth_stream() as depths:
    market.push('only', asks=[('100', '1')], at=1)
    depth = await newest(depths)
  with pytest.raises(FrozenInstanceError):
    setattr(depth, 'asks', ())
  with pytest.raises(FrozenInstanceError):
    setattr(depth.asks[0], 'qty', Decimal(9))


async def test_a_slow_reader_gets_only_the_newest():
  """Estimates it never read are counted, not queued."""
  market = OneFeedMarket()
  async with market.estimated_depth_stream() as depths:
    for i in range(3):
      market.push('only', asks=[(str(100 + i), '1')], at=i)
      await settle()
    depth = await newest(depths)
    assert side(depth.asks) == [('102', '1')]
    assert skipped(depths) == 2


async def test_a_failed_feed_ends_the_stream_and_a_new_one_starts_empty():
  """No level from before the disconnection is in an estimate after it."""
  market = FeedsMarket()
  async with market.estimated_depth_stream() as depths:
    market.push('l2', asks=[('100', '1'), ('200', '9')], at=1)
    await newest(depths)
    market.feeds['fast'].fail(NetworkError('dropped'))
    with pytest.raises(NetworkError, match='dropped'):
      await newest(depths)
  assert not market.feeds
  async with market.estimated_depth_stream() as depths:
    market.push('bbo', asks=[('101', '1')], at=2)
    depth = await newest(depths)
  assert side(depth.asks) == [('101', '1')]


async def test_a_feed_that_ends_ends_the_stream():
  """The reader is not left waiting on the other feeds."""
  market = FeedsMarket()
  async with market.estimated_depth_stream() as depths:
    market.feeds['fast'].close()
    async with asyncio.timeout(1):
      assert [depth async for depth in depths] == []


async def test_a_feed_that_cannot_open_closes_the_others():
  """The failure leaves the `async with`, and no feed stays open."""

  @dataclass(frozen=True)
  class Broken(FeedsMarket):
    """The last feed cannot be opened."""

    @asynccontextmanager
    async def depth_stream(self, **kwargs: Any) -> AsyncIterator[Any]:
      if kwargs['settings'] == {'hyperliquid': {'depth_source': 'l2'}}:
        raise NetworkError('refused')
      async with super().depth_stream(**kwargs) as books:
        yield books

  market = Broken()
  with pytest.raises(NetworkError, match='refused'):
    async with market.estimated_depth_stream():
      pass
  assert not market.feeds


async def test_indicative_depth_is_not_estimated():
  """A market declaring no feed refuses, before opening anything."""

  @dataclass(frozen=True)
  class Indicative(FeedsMarket):
    """A market nobody quotes."""

    ESTIMATE_FEEDS = ()

  market = Indicative()
  with pytest.raises(NotImplementedError, match='indicative'):
    async with market.estimated_depth_stream():
      pass
  assert not market.feeds
