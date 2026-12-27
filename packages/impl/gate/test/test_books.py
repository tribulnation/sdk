"""Order books, fetched and streamed."""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_core import exceptions as typed
from typed_gate import Gate
from tribulnation.sdk.core import NetworkError, ValidationError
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
  """One per market, and each reader has its own number of levels. The pair and the
  contract of the same name do not share."""
  pair, contract = Channel([[snapshot()]]), Channel([[snapshot()]])
  monkeypatch.setattr(client.streams.spot, 'obu', pair)
  monkeypatch.setattr(client.streams.futures, 'obu', contract)
  [whole], [top], [other] = await asyncio.gather(
    read(spot, 1), read(spot, 1, levels=1), read(perp, 1)
  )
  assert (len(whole.bids), len(top.bids)) == (2, 1)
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
