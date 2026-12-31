"""Order books, fetched and streamed."""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_core import exceptions as typed
from typed_gate import Gate
from tribulnation.sdk.core import NetworkError, ValidationError, skipped
from tribulnation.sdk.market import Book, Market, PerpMarket, SpotMarket

from .fakes import Answers, Channel

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
Levels = list[tuple[Decimal, Decimal]]


def levels(*rows: tuple[int, int]) -> Levels:
  """Prices and sizes."""
  return [(Decimal(price), Decimal(size)) for price, size in rows]


def push(first: int, last: int, *, bids: Levels = [], asks: Levels = []) -> Any:
  """An update, which leaves out a side that did not change."""
  row: Any = {'t': NOW, 's': 'ob.BTC_USDT.400', 'U': first, 'u': last}
  if bids:
    row['b'] = bids
  if asks:
    row['a'] = asks
  return {'result': row}


def snapshot(last: int = 5) -> Any:
  """A whole book."""
  row: Any = {'t': NOW, 's': 'ob.BTC_USDT.400', 'full': True, 'u': last}
  return {'result': {**row, 'b': levels((100, 3), (99, 1)), 'a': levels((101, 2))}}


def quote(bid: str, bid_size: str, ask: str, ask_size: str) -> Any:
  """A best bid and ask as Gate sends it: the client does not validate this channel."""
  ms = int(NOW.timestamp() * 1000)
  sides = {'b': bid, 'B': bid_size, 'a': ask, 'A': ask_size}
  return {
    'channel': 'book_ticker',
    'event': 'update',
    'time': ms // 1000,
    'time_ms': ms,
    'result': {**sides, 't': ms, 's': 'BTC_USDT', 'u': 7},
  }


async def read(market: Market, count: int, **kwargs: Any) -> list[Book]:
  """The next books of a new reader."""
  books: list[Book] = []
  async with asyncio.timeout(2):
    async with market.depth_stream(queue_size=100, overflow='fail', **kwargs) as stream:
      async for book in stream:
        books.append(book)
        if len(books) == count:
          break
  return books


def sides(book: Book) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
  """Prices and sizes."""
  return (
    [(int(e.price), f'{e.qty:f}') for e in book.bids],
    [(int(e.price), f'{e.qty:f}') for e in book.asks],
  )


async def test_a_fetched_spot_book(
  client: Gate, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket
):
  """Never more than 100 levels, since Gate serves deeper books late."""
  row: dict[str, Any] = {
    'bids': levels((100, 3)),
    'asks': levels((101, 2)),
    'current': NOW,
  }
  books = Answers(row)
  monkeypatch.setattr(client.spot, 'order_book', books)
  book = await spot.depth()
  assert (sides(book), book.time) == (([(100, '3')], [(101, '2')]), NOW)
  await spot.depth(levels=5)
  await spot.depth(levels=1000)
  assert [call['limit'] for call in books.calls] == [100, 5, 100]
  assert books.calls[0]['currency_pair'] == 'BTC_USDT'


async def test_a_fetched_perp_book(
  client: Gate, monkeypatch: pytest.MonkeyPatch, perp: PerpMarket
):
  """In BTC, not in contracts."""
  side = [{'p': Decimal(100), 's': Decimal(3)}]
  books = Answers({'bids': side, 'asks': [], 'current': NOW})
  monkeypatch.setattr(client.futures, 'order_book', books)
  assert sides(await perp.depth()) == ([(100, '0.03')], [])
  await perp.depth(levels=1000)
  assert [call['limit'] for call in books.calls] == [300, 300]
  assert (books.calls[0]['contract'], books.calls[0]['settle']) == ('BTC_USDT', 'usdt')


async def test_levels_are_positive(spot: SpotMarket):
  """Asking for none is an error."""
  with pytest.raises(ValueError):
    await spot.depth(levels=0)
  with pytest.raises(ValueError):
    await read(spot, 1, levels=0)


async def test_updates_change_the_book(
  client: Gate, monkeypatch: pytest.MonkeyPatch, perp: PerpMarket
):
  """A size of 0 removes a level, and another whole book starts again."""
  updates = [
    push(6, 8, bids=levels((100, 0)), asks=levels((102, 4))),
    push(9, 9),
    snapshot(20),
    push(21, 21, asks=levels((101, 7))),
  ]
  channel = Channel([[snapshot(), *updates]])
  monkeypatch.setattr(client.streams.futures, 'obu', channel)
  first, second, same, again, last = await read(perp, 5)
  assert sides(first) == ([(100, '0.03'), (99, '0.01')], [(101, '0.02')])
  assert sides(second) == ([(99, '0.01')], [(101, '0.02'), (102, '0.04')])
  assert sides(same) == sides(second)
  assert sides(again) == sides(first)
  assert sides(last)[1] == [(101, '0.07')]
  assert channel.subscribed == [{'args': ('BTC_USDT',), 'level': 400, 'settle': 'usdt'}]
  assert channel.unsubscribed == 1


@pytest.mark.parametrize(
  ('messages', 'error'),
  [
    ([snapshot(), push(7, 7)], NetworkError),
    ([snapshot(), typed.ValidationError('unreadable')], ValidationError),
    ([snapshot(), typed.NetworkError('dropped')], NetworkError),
  ],
)
async def test_a_broken_stream_ends_and_can_start_again(
  client: Gate,
  monkeypatch: pytest.MonkeyPatch,
  spot: SpotMarket,
  messages: list[Any],
  error: type[Exception],
):
  """A lost or unreadable message never leaves a wrong book. A new subscription works,
  even if it first gets what was left of the old one."""
  channel = Channel([messages, [push(6, 6), snapshot()]])
  monkeypatch.setattr(client.streams.spot, 'obu', channel)
  with pytest.raises(error):
    await read(spot, 9)
  [book] = await read(spot, 1)
  assert len(book.bids) == 2
  assert channel.subscribed == 2 * [{'args': ('BTC_USDT',), 'level': 400}]


async def test_readers_share_one_subscription(
  client: Gate, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket, perp: PerpMarket
):
  """One per market and channel, and each reader has its own number of levels. The pair
  and the contract of the same name do not share."""
  deep = snapshot()
  deep['result']['b'] = levels(*((100 - i, 3) for i in range(60)))
  pair, contract = Channel([[deep]]), Channel([[snapshot()]])
  monkeypatch.setattr(client.streams.spot, 'obu', pair)
  monkeypatch.setattr(client.streams.futures, 'obu', contract)
  [whole], [top], [other] = await asyncio.gather(
    read(spot, 1), read(spot, 1, levels=51), read(perp, 1)
  )
  assert (len(whole.bids), len(top.bids)) == (60, 51)
  assert (whole.bids[0].qty, other.bids[0].qty) == (3, Decimal('0.03'))
  assert (len(pair.subscribed), len(contract.subscribed)) == (1, 1)


async def test_joining_while_the_channel_closes(
  client: Gate, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket
):
  """The client refuses a second subscription: an SDK error, and the next one works."""
  channel = Channel([[snapshot()]])
  closing = [True]

  async def obu(*args: Any, **params: Any) -> Any:
    """Refuse the first subscription, as the client does until the old one is closed."""
    if closing:
      closing.clear()
      raise RuntimeError('Already subscribed')
    return await channel(*args, **params)

  monkeypatch.setattr(client.streams.spot, 'obu', obu)
  with pytest.raises(NetworkError):
    await read(spot, 1)
  assert len(await read(spot, 1)) == 1


@pytest.mark.parametrize(
  ('levels', 'channel', 'bids'), [(1, 'quotes', 1), (2, 'obu', 2), (None, 'obu', 2)]
)
async def test_one_level_reads_the_best_bid_and_ask(
  client: Gate,
  monkeypatch: pytest.MonkeyPatch,
  spot: SpotMarket,
  perp: PerpMarket,
  levels: int | None,
  channel: str,
  bids: int,
):
  """Any other number reads a book. Contracts are in BTC."""
  opened: dict[str, list[Channel]] = {'quotes': [], 'obu': []}
  for streams in (client.streams.spot, client.streams.futures):
    quotes, books = Channel([[quote('100', '3', '101', '2')]]), Channel([[snapshot()]])
    monkeypatch.setattr(streams, 'book_ticker', quotes)
    monkeypatch.setattr(streams, 'obu', books)
    opened['quotes'].append(quotes)
    opened['obu'].append(books)
  [pair], [contract] = (
    await read(spot, 1, levels=levels),
    await read(perp, 1, levels=levels),
  )
  assert (pair.bids[0].qty, pair.asks[0].qty) == (3, 2)
  assert (contract.bids[0].qty, contract.asks[0].qty) == (
    Decimal('0.03'),
    Decimal('0.02'),
  )
  assert (len(pair.bids), len(contract.bids)) == (bids, bids)
  assert pair.time == contract.time == NOW
  assert {name for name, fakes in opened.items() for f in fakes if f.subscribed} == {
    channel
  }
  if channel == 'quotes':
    assert [fake.subscribed for fake in opened['quotes']] == [
      [{'args': (['BTC_USDT'],), 'validate': False}],
      [{'args': (['BTC_USDT'],), 'settle': 'usdt', 'validate': False}],
    ]


@pytest.mark.parametrize(
  ('levels', 'level'), [(2, 50), (50, 50), (51, 400), (1000, 400), (None, 400)]
)
async def test_up_to_50_levels_read_the_faster_channel(
  client: Gate,
  monkeypatch: pytest.MonkeyPatch,
  spot: SpotMarket,
  perp: PerpMarket,
  levels: int | None,
  level: int,
):
  """Gate sends 50 levels every 20 ms, and 400 every 100 ms."""
  pair, contract = Channel([[snapshot()]]), Channel([[snapshot()]])
  monkeypatch.setattr(client.streams.spot, 'obu', pair)
  monkeypatch.setattr(client.streams.futures, 'obu', contract)
  await read(spot, 1, levels=levels)
  await read(perp, 1, levels=levels)
  assert [c['level'] for c in pair.subscribed + contract.subscribed] == [level, level]


async def test_an_estimate_reads_the_three_channels(
  client: Gate, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket
):
  """On one connection: the best bid and ask, 50 levels and 400."""
  quotes = Channel([[quote('100', '3', '101', '2')]])
  books = Channel([[snapshot()], [snapshot()]])
  monkeypatch.setattr(client.streams.spot, 'book_ticker', quotes)
  monkeypatch.setattr(client.streams.spot, 'obu', books)
  async with asyncio.timeout(2), spot.estimated_depth_stream() as depths:
    await anext(aiter(depths))
    await asyncio.sleep(0.01)
  assert (len(quotes.subscribed), [c['level'] for c in books.subscribed]) == (
    1,
    [50, 400],
  )


@pytest.mark.parametrize('ask', [('', ''), ('', '0'), ('0', '0'), ('101', '0')])
async def test_a_best_bid_without_an_ask(
  client: Gate,
  monkeypatch: pytest.MonkeyPatch,
  spot: SpotMarket,
  perp: PerpMarket,
  ask: tuple[str, str],
):
  """An empty side is an empty list, never a price of 0."""
  for streams in (client.streams.spot, client.streams.futures):
    monkeypatch.setattr(streams, 'book_ticker', Channel([[quote('100', '3', *ask)]]))
  [pair], [contract] = await read(spot, 1, levels=1), await read(perp, 1, levels=1)
  assert sides(pair) == ([(100, '3')], [])
  assert sides(contract) == ([(100, '0.03')], [])


async def test_an_unreadable_best_bid_and_ask(
  client: Gate, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket
):
  """It ends the stream with an error of the SDK."""
  channel = Channel([[quote('100', '3', 'none', '2')]])
  monkeypatch.setattr(client.streams.spot, 'book_ticker', channel)
  with pytest.raises(ValidationError):
    await read(spot, 1, levels=1)


async def test_one_level_runs_beside_the_whole_book(
  client: Gate, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket
):
  """Two readers of one level share a subscription of its own, and get the newest."""
  rows = [quote(price, '1', '101', '1') for price in ('97', '98', '99')]
  quotes, books = Channel([rows]), Channel([[snapshot()]])
  monkeypatch.setattr(client.streams.spot, 'book_ticker', quotes)
  monkeypatch.setattr(client.streams.spot, 'obu', books)
  async with (
    asyncio.timeout(2),
    spot.depth_stream() as deep,
    spot.depth_stream(levels=1) as top,
  ):
    async with spot.depth_stream(levels=1) as again:
      await asyncio.sleep(0.01)
      for stream in (top, again):
        assert (await anext(aiter(stream))).bids[0].price == 99
        assert skipped(stream) == 2
    assert quotes.unsubscribed == 0
    assert len((await anext(aiter(deep))).bids) == 2
  assert (len(quotes.subscribed), len(books.subscribed)) == (1, 1)
  assert (quotes.unsubscribed, books.unsubscribed) == (1, 1)
