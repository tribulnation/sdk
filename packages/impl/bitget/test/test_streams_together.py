"""Order books, from the request and the live feed of Bitget's v3 API.

One client streams a coin's spot, margin and perpetual markets at once. That needs
typed-bitget 0.6.4: before it, the second market of the same symbol failed with
`Already subscribed to channel "books:<symbol>"`.
"""

from decimal import Decimal
import asyncio
import json

from typing_extensions import Any, Callable, TypeVar
import pytest
from websockets.asyncio.server import ServerConnection, serve
from typed_bitget import Bitget
from typed_bitget.core.transport.ws.uta import UtaSocketStreamClient

from tribulnation.bitget.core import SdkMixin
from tribulnation.bitget.market import MarginMarket, SpotMarket
from tribulnation.bitget.market.impl import Cache
from tribulnation.bitget.market.perp_market import PerpMarket
from tribulnation.sdk.core import Context
from tribulnation.sdk.market import Book

Fn = TypeVar('Fn', bound=Callable[..., Any])

SYMBOL = 'EVAAUSDT'
BIDS = {'spot': '1', 'usdt-futures': '2'}
"""Best bid of each market's snapshot, telling them apart."""


async def serve_books(ws: ServerConnection):
  """Ack every subscription and push that market's snapshot, as Bitget does."""
  async for raw in ws:
    msg = json.loads(raw)
    arg = msg['args'][0]
    await ws.send(json.dumps({'event': msg['op'], 'arg': arg}))
    if msg['op'] == 'subscribe':
      bid = BIDS[arg['instType']]
      levels: dict[str, Any] = {
        'b': [[bid, '1']],
        'a': [[str(3 + i), '1'] for i in range(300)],
        'ts': '0',
        'seq': 1,
        'pseq': 0,
      }
      push: dict[str, Any] = {
        'action': 'snapshot',
        'arg': arg,
        'data': [levels],
        'ts': 0,
      }
      await ws.send(json.dumps(push))


async def first_book(market: SpotMarket | MarginMarket | PerpMarket) -> Book:
  """The first book `market` streams, held open until the others have read theirs."""
  async with market.depth_stream() as books:
    async for book in books:
      await asyncio.sleep(0.05)
      return book
  raise AssertionError('the stream ended before a book')


async def test_each_market_of_a_coin_streams_its_own_book():
  """Spot and margin read the spot book, the perpetual its own."""
  async with serve(serve_books, '127.0.0.1', 0) as server:
    client = Bitget.new(public=True)
    port = next(iter(server.sockets)).getsockname()[1]
    streams = client.uta_streams.client
    assert isinstance(streams, UtaSocketStreamClient)
    streams.public_conn.url = f'ws://127.0.0.1:{port}'
    account, cache = SdkMixin(client=client, uta=True), Cache()
    async with client:
      books = await asyncio.wait_for(
        asyncio.gather(
          *(
            first_book(cls(account=account, cache=cache, symbol=SYMBOL))
            for cls in (SpotMarket, MarginMarket, PerpMarket)
          )
        ),
        5,
      )
  assert [b.best_bid.price for b in books] == [Decimal(1), Decimal(1), Decimal(2)]
  # 200 levels unless the caller asks for more.
  assert [len(b.asks) for b in books] == [200, 200, 200]


@pytest.mark.parametrize(
  ('market', 'category'),
  [(SpotMarket, 'SPOT'), (MarginMarket, 'SPOT'), (PerpMarket, 'USDT-FUTURES')],
)
@pytest.mark.parametrize(('levels', 'limit'), [(None, 150), (7, 7), (5000, 1000)])
async def test_a_book_is_requested_with_an_explicit_limit(
  monkeypatch: pytest.MonkeyPatch,
  market: type[SpotMarket] | type[MarginMarket] | type[PerpMarket],
  category: str,
  levels: int | None,
  limit: int,
):
  """Bitget answers 5 levels without a limit and refuses one over 1000. A margin pair's
  book is its spot pair's."""
  client = Bitget.new(public=True)
  sent: list[tuple[str, str, int]] = []

  async def orderbook(
    self: object, category: str, *, symbol: str, limit: int, **_: Any
  ):
    sent.append((category, symbol, limit))
    return {'a': [(65.48, 34.087)], 'b': [(65.45, 18.5595)]}

  monkeypatch.setattr(type(client.uta.market), 'orderbook', orderbook)
  account = SdkMixin(client=client, uta=False)
  paths: list[tuple[str, ...]] = []

  def record(fn: Fn, ctx: Context) -> Fn:
    paths.append(ctx.path)
    return fn

  bound = market(account=account, cache=Cache(), symbol=SYMBOL)
  book = await Context(middleware=(record,)).call(bound.depth, levels=levels)
  # Middleware sees `depth`, though the three markets share one.
  assert paths == [('depth',), ('depth', 'call')]
  assert sent == [(category, SYMBOL, limit)]
  assert book.best_bid == Book.Entry(Decimal('65.45'), Decimal('18.5595'))
  assert book.best_ask == Book.Entry(Decimal('65.48'), Decimal('34.087'))
