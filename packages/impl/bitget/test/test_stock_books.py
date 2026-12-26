"""Stock tokens' order books come from Bitget's v3 API, every other spot book from v2.

v2 refuses a stock token's book (`40502`) and streams it as one empty snapshot numbered
0, which read as a real book is a market with no orders.
"""

from datetime import timedelta
from decimal import Decimal
import asyncio
import json

from typing_extensions import Any, AsyncIterator, Literal, cast
import pytest
from websockets.asyncio.server import ServerConnection, serve
from typed_bitget import Bitget
from typed_bitget.classic_streams.orderbook import OrderBookPush
from typed_bitget.core.transport.ws.classic import ClassicSocketStreamClient
from typed_bitget.core.transport.ws.uta import UtaSocketStreamClient
from typed_bitget.uta_streams.orderbook import OrderbookPush as UtaOrderBookPush

from tribulnation.bitget.core import SdkMixin
from tribulnation.bitget.market import MarginMarket, SpotMarket
from tribulnation.bitget.market.impl import Cache, merged_books, mixin
from tribulnation.sdk.core import NetworkError
from tribulnation.sdk.market import Book

STOCK, COIN = 'RMSTRUSDT', 'ZECUSDT'

Levels = list[tuple[str, str]]


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
  """Every public request sent, answered by a fake of the v3 catalogue and both books."""
  sent: list[tuple[Any, ...]] = []
  client = Bitget.new(public=True)

  async def instruments(self: object, category: str, **kwargs: Any):
    sent.append(('instruments', category))
    return [
      {'symbol': STOCK, 'symbolType': 'stock'},
      {'symbol': COIN, 'symbolType': 'crypto'},
    ]

  async def v3_book(self: object, category: str, *, symbol: str, limit: int, **_: Any):
    sent.append(('v3', category, symbol, limit))
    return {'a': [(65.48, 34.087)], 'b': [(65.45, 18.5595)]}

  async def v2_book(self: object, symbol: str, *, limit: int | None, **_: Any):
    sent.append(('v2', symbol, limit))
    return {
      'asks': [(Decimal('50.1'), Decimal(1))],
      'bids': [(Decimal(50), Decimal(1))],
    }

  monkeypatch.setattr(type(client.uta.market), 'instruments', instruments)
  monkeypatch.setattr(type(client.uta.market), 'orderbook', v3_book)
  monkeypatch.setattr(type(client.classic.spot), 'orderbook', v2_book)
  return sent


def spot_market(symbol: str, client: Bitget | None = None) -> SpotMarket:
  """A spot market over a credential-free client."""
  account = SdkMixin(client=client or Bitget.new(public=True), uta=True)
  return SpotMarket(account=account, cache=Cache(), symbol=symbol)


@pytest.mark.parametrize('market_type', [SpotMarket, MarginMarket])
@pytest.mark.parametrize(('levels', 'limit'), [(None, 150), (7, 7), (5000, 150)])
async def test_a_stock_book_is_requested_from_v3(
  requests: list[tuple[Any, ...]],
  market_type: type[SpotMarket] | type[MarginMarket],
  levels: int | None,
  limit: int,
):
  """The limit is always sent: v3 answers 5 levels without one and refuses 5000. A
  margin pair's book is its spot pair's, stock tokens included."""
  account = SdkMixin(client=Bitget.new(public=True), uta=True)
  market = market_type(account=account, cache=Cache(), symbol=STOCK)
  book = await market.depth(levels=levels)
  assert requests == [('instruments', 'SPOT'), ('v3', 'SPOT', STOCK, limit)]
  assert book.best_bid == Book.Entry(Decimal('65.45'), Decimal('18.5595'))
  assert book.best_ask == Book.Entry(Decimal('65.48'), Decimal('34.087'))


async def test_a_coin_book_is_still_requested_from_v2(
  requests: list[tuple[Any, ...]],
):
  """The catalogue is read once per client, however many books are read at once."""
  coin = spot_market(COIN)
  stock = SpotMarket(account=coin.account, cache=coin.cache, symbol=STOCK)
  await asyncio.gather(coin.depth(), coin.depth(levels=5), stock.depth())
  assert requests[0] == ('instruments', 'SPOT')
  assert sorted(requests[1:], key=str) == [
    ('v2', COIN, 5),
    ('v2', COIN, None),
    ('v3', 'SPOT', STOCK, 150),
  ]


async def test_a_stock_listed_after_the_catalogue_was_read_is_found(
  requests: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch
):
  """A long-running client reads the catalogue again for a symbol it lacks."""
  monkeypatch.setattr(mixin, 'NEW_LISTING_TTL', timedelta(0))
  market = spot_market(STOCK)

  async def old_catalogue() -> dict[str, str]:
    return {COIN: 'crypto'}

  await market.cache.reads.read('spot_types', old_catalogue, ttl=None)
  assert await market.is_stock_token(STOCK)
  assert not await market.is_stock_token(COIN)
  assert requests == [('instruments', 'SPOT')]


async def serve_v3(ws: ServerConnection):
  """Ack a v3 `books` subscription and push its snapshot and one update."""
  async for raw in ws:
    msg = json.loads(raw)
    arg = msg['args'][0]
    await ws.send(json.dumps({'event': msg['op'], 'arg': arg}))
    if msg['op'] == 'subscribe':
      assert arg == {'instType': 'spot', 'topic': 'books', 'symbol': STOCK}
      snapshot: dict[str, Any] = {
        'a': [['65.48', '3']],
        'b': [['65.45', '1']],
        'seq': 20,
        'pseq': 0,
      }
      update: dict[str, Any] = {'a': [], 'b': [['65.46', '40']], 'seq': 30, 'pseq': 15}
      for action, levels in (('snapshot', snapshot), ('update', update)):
        data: list[dict[str, Any]] = [{**levels, 'ts': '0', 'maxdepth': '1000'}]
        push: dict[str, Any] = {'action': action, 'arg': arg, 'data': data, 'ts': 0}
        await ws.send(json.dumps(push))


async def serve_v2(ws: ServerConnection):
  """Ack a v2 `books` subscription and push a coin's snapshot."""
  async for raw in ws:
    msg = json.loads(raw)
    arg = msg['args'][0]
    await ws.send(json.dumps({'event': msg['op'], 'arg': arg}))
    if msg['op'] == 'subscribe':
      assert arg == {'instType': 'SPOT', 'channel': 'books', 'instId': COIN}
      levels: dict[str, Any] = {
        'asks': [['51', '1']],
        'bids': [['50', '1']],
        'ts': '0',
        'seq': 1,
      }
      push: dict[str, Any] = {
        'action': 'snapshot',
        'arg': arg,
        'data': [levels],
        'ts': 0,
      }
      await ws.send(json.dumps(push))


async def first_books(market: SpotMarket, count: int) -> list[Book]:
  """The first `count` books `market` streams."""
  books: list[Book] = []
  async with market.depth_stream(queue_size=10) as stream:
    async for book in stream:
      books.append(book)
      if len(books) == count:
        return books
  raise AssertionError('the stream ended early')


async def test_each_kind_of_symbol_streams_from_its_own_api(
  requests: list[tuple[Any, ...]],
):
  """A stock token streams from the v3 socket and a coin from the v2 one."""
  async with (
    serve(serve_v3, '127.0.0.1', 0) as v3,
    serve(serve_v2, '127.0.0.1', 0) as v2,
  ):
    client = Bitget.new(public=True)
    uta, classic = client.uta_streams.client, client.classic_streams.client
    assert isinstance(uta, UtaSocketStreamClient)
    assert isinstance(classic, ClassicSocketStreamClient)
    for conn, server in ((uta.public_conn, v3), (classic.public_conn, v2)):
      port = next(iter(server.sockets)).getsockname()[1]
      conn.url = f'ws://127.0.0.1:{port}'
    async with client:
      stock, coin = await asyncio.wait_for(
        asyncio.gather(
          first_books(spot_market(STOCK, client), 2),
          first_books(spot_market(COIN, client), 1),
        ),
        5,
      )
  assert [b.best_bid.price for b in stock] == [Decimal('65.45'), Decimal('65.46')]
  assert coin[0].best_bid.price == Decimal(50)


def v3_push(
  action: Literal['snapshot', 'update'], seq: int, pseq: int, bids: Levels
) -> UtaOrderBookPush:
  """One v3 `books` push."""
  frame: dict[str, Any] = {
    'action': action,
    'arg': {'instType': 'spot', 'topic': 'books', 'symbol': STOCK},
    'data': [
      {
        'a': [],
        'b': [(Decimal(p), Decimal(q)) for p, q in bids],
        'seq': seq,
        'pseq': pseq,
      }
    ],
  }
  return cast(UtaOrderBookPush, frame)


async def replay(
  *frames: OrderBookPush | UtaOrderBookPush,
) -> AsyncIterator[OrderBookPush | UtaOrderBookPush]:
  """Replay pushes."""
  for frame in frames:
    yield frame


async def test_the_first_update_may_follow_a_push_older_than_the_snapshot():
  """A stock snapshot is often numbered later than the last change it includes; taken
  for a lost update, the stream would fail on every connection."""
  books = [
    book
    async for book in merged_books(
      replay(
        v3_push('snapshot', 20, 0, [('65.45', '1')]),
        v3_push('update', 30, 15, [('65.46', '2')]),
        v3_push('update', 40, 30, [('65.45', '0')]),
      )
    )
  ]
  assert [e.price for e in books[-1].bids] == [Decimal('65.46')]


@pytest.mark.parametrize(
  'updates',
  [
    pytest.param([(40, 30)], id='first update after a newer push'),
    pytest.param([(30, 20), (50, 40)], id='later update after a newer push'),
    pytest.param([(30, 20), (50, 25)], id='later update after an older push'),
  ],
)
async def test_a_lost_stock_update_fails_the_stream(updates: list[tuple[int, int]]):
  """Any other break in the chain fails the stream rather than serve a wrong book."""
  frames = [v3_push('update', seq, pseq, []) for seq, pseq in updates]
  with pytest.raises(NetworkError, match=f'{STOCK} out of sequence'):
    async for _ in merged_books(replay(v3_push('snapshot', 20, 0, []), *frames)):
      pass


async def test_an_update_without_a_snapshot_fails_the_stream():
  """It changes a book never received, so folding it would serve half a book."""
  with pytest.raises(NetworkError, match='out of sequence'):
    async for _ in merged_books(replay(v3_push('update', 30, 20, [('65', '1')]))):
      pass


@pytest.mark.parametrize(('seq', 'delivered'), [(0, 0), (245416983129, 1)])
async def test_only_an_unserved_book_is_held_back(seq: int, delivered: int):
  """v2 numbers the empty snapshot of a book it does not serve 0. A coin not yet open
  has an empty book with a real number, and that one is delivered."""
  frame: dict[str, Any] = {
    'action': 'snapshot',
    'arg': {'instType': 'SPOT', 'channel': 'books', 'instId': COIN},
    'data': [{'asks': [], 'bids': [], 'seq': seq}],
  }
  books = [b async for b in merged_books(replay(cast(OrderBookPush, frame)))]
  assert len(books) == delivered
