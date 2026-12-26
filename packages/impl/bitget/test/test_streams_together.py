"""One client streams the books of a coin's spot, margin and perpetual markets at once.

Needs typed-bitget 0.6.4: before it, the second market of the same symbol failed with
`Already subscribed to channel "books:<symbol>"`.
"""

from decimal import Decimal
import asyncio
import json

from typing_extensions import Any
import pytest
from websockets.asyncio.server import ServerConnection, serve
from typed_bitget import Bitget
from typed_bitget.core.transport.ws.classic import ClassicSocketStreamClient

from tribulnation.bitget.core import SdkMixin
from tribulnation.bitget.market import MarginMarket, SpotMarket
from tribulnation.bitget.market.impl import Cache
from tribulnation.bitget.market.perp_market import PerpMarket
from tribulnation.sdk.market import Book

SYMBOL = 'EVAAUSDT'
BIDS = {'SPOT': '1', 'USDT-FUTURES': '2'}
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
        'bids': [[bid, '1']],
        'asks': [['3', '1']],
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


async def first_book(market: SpotMarket | MarginMarket | PerpMarket) -> Book:
  """The first book `market` streams, held open until the others have read theirs."""
  async with market.depth_stream() as books:
    async for book in books:
      await asyncio.sleep(0.05)
      return book
  raise AssertionError('the stream ended before a book')


async def crypto_instruments(self: object, category: str, **kwargs: Any):
  """The v3 catalogue row that tells a coin from a stock token."""
  return [{'symbol': SYMBOL, 'symbolType': 'crypto'}]


async def test_each_market_of_a_coin_streams_its_own_book(
  monkeypatch: pytest.MonkeyPatch,
):
  """Spot and margin read the spot book, the perpetual its own."""
  async with serve(serve_books, '127.0.0.1', 0) as server:
    client = Bitget.new(public=True)
    monkeypatch.setattr(type(client.uta.market), 'instruments', crypto_instruments)
    port = next(iter(server.sockets)).getsockname()[1]
    streams = client.classic_streams.client
    assert isinstance(streams, ClassicSocketStreamClient)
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
