"""A stand-in Bitstamp client answering with replies recorded from the public API, so no
test opens a connection.

The files in `fixtures/` are replies of 2026-12-23, cut to a few markets and levels:

- `markets.json`, `tickers.json`: two spot markets with prices (`EUR/USD` with an index
  price), one without asks (`ATOM/USD`), one disabled (`PNUT/USD`) and two perpetuals.
- `ticker.json`, `order_book.json`, `order_book_message.json`: `BTC/USD-PERP`.
- `funding_rate.json`: `GOLD/USD-PERP`, whose next charge skips one.
- `candles.json`: 13 hourly candles of `BTC/USD`.

Three more are replies of 2026-12-27 to a real account, with made-up IDs and times:

- `order_statuses.json`: an order resting, one that ended unfilled, a buy and a sale of
  `BTC/USD` and a sale of `USDC/USD`, all three filled.
- `order_events.json`: the events of the four `BTC/USD` orders.
- `trading_fee.json`: `BTC/USD`.

The rest about the account (`FakePrivate` and the functions that build its rows) is made up.
"""

import asyncio
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import socket
from types import SimpleNamespace

from pydantic import TypeAdapter
import pytest
from typing_extensions import Literal, NoReturn, TypeVar, cast
from typed_bitstamp import Bitstamp
from typed_bitstamp.core.auth import Credentials
from typed_bitstamp.core.exc import ApiError as ClientApiError
from typed_bitstamp.core.exc import BadRequest as ClientBadRequest
from typed_bitstamp.market.funding_rate import CurrentFundingRate
from typed_bitstamp.market.funding_rate_history import (
  FundingRateHistory,
  FundingRates,
  HistoricalFundingRate,
)
from typed_bitstamp.market.markets import MarketInfo
from typed_bitstamp.market.ohlc import Candle, CandlesReply
from typed_bitstamp.market.order_book import MarketOrderBook
from typed_bitstamp.market.ticker import MarketTicker
from typed_bitstamp.market.tickers import ListedTicker
from typed_bitstamp.orders.cancel_order import CanceledOrder
from typed_bitstamp.orders.cancel_order import Request as CancelRequest
from typed_bitstamp.orders.order_status import OrderStatus, OrderTransaction
from typed_bitstamp.orders.order_status import Request as StatusRequest
from typed_bitstamp.schemas import (
  AccountBalance,
  CanceledOrders,
  MarketTradingFees,
  OpenOrder,
  OrderEvent,
  PlacedOrder,
)
from typed_bitstamp.streams.public.order_book import OrderBookMessage
from typed_core.util import Stream, StreamManager

from tribulnation.bitstamp import BitstampMarket
from tribulnation.bitstamp.core import Shared

T = TypeVar('T')
FIXTURES = Path(__file__).parent / 'fixtures'
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def recorded(name: str, type: type[T]) -> T:
  """A recorded reply, parsed as the client parses it."""
  return TypeAdapter(type).validate_json((FIXTURES / f'{name}.json').read_bytes())


class FakeMarket:
  """The public REST operations. A test can change the replies."""

  def __init__(self):
    self.requests: list[tuple[str, dict[str, object]]] = []
    """Every operation requested, with its arguments."""
    self.errors: list[Exception | None] = []
    """What the next requests raise, in order; `None` lets one through."""
    self.market_rows = recorded('markets', list[MarketInfo])
    self.ticker_rows = recorded('tickers', list[ListedTicker])
    self.ticker_row = recorded('ticker', MarketTicker)
    self.book = recorded('order_book', MarketOrderBook)
    self.candles = recorded('candles', list[Candle])
    self.funding = recorded('funding_rate', CurrentFundingRate)
    self.charges: list[HistoricalFundingRate] = []
    """Every past charge, oldest first."""

  def request(self, operation: str, **arguments: object):
    """Record a request, and fail it if a test said so."""
    self.requests.append((operation, arguments))
    if self.errors and (error := self.errors.pop(0)) is not None:
      raise error

  async def markets(self) -> list[MarketInfo]:
    """Every market."""
    self.request('markets')
    await asyncio.sleep(0)  # Lets another caller in before the reply.
    return self.market_rows

  async def tickers(self) -> list[ListedTicker]:
    """The ticker of every market."""
    self.request('tickers')
    return self.ticker_rows

  async def ticker(self, market_symbol: str) -> MarketTicker:
    """The ticker of one market."""
    self.request('ticker', market_symbol=market_symbol)
    return self.ticker_row

  async def order_book(self, market_symbol: str, *, group: int) -> MarketOrderBook:
    """The whole book of one market."""
    self.request('order_book', market_symbol=market_symbol, group=group)
    return self.book

  async def ohlc(
    self, market_symbol: str, *, step: int, limit: int, end: datetime
  ) -> CandlesReply:
    """The `limit` slots up to the one containing `end`, as Bitstamp counts them: slots
    without a candle yet count too."""
    self.request('ohlc', market_symbol=market_symbol, step=step, limit=limit, end=end)
    assert 1 <= limit <= 1000
    width = timedelta(seconds=step)
    last = end - (end - EPOCH) % width
    rows = [c for c in self.candles if last - limit * width < c['timestamp'] <= last]
    return {'data': {'ohlc': rows}}

  async def funding_rate(self, market_symbol: str) -> CurrentFundingRate:
    """The current funding rate of one perpetual."""
    self.request('funding_rate', market_symbol=market_symbol)
    return self.funding

  funding_rate_history_paged = FundingRateHistory.funding_rate_history_paged

  async def funding_rate_history(
    self,
    market_symbol: str,
    *,
    limit: int | None = None,
    since_timestamp: datetime | None = None,
    until_timestamp: datetime | None = None,
    validate: bool | None = None,
  ) -> FundingRates:
    """The newest 100 charges of a range in whole seconds, or Bitstamp's error for a
    range without any."""
    self.request('funding_rate_history', market_symbol=market_symbol)
    rows = [
      row
      for row in self.charges
      if (
        since_timestamp is None
        or row['timestamp'] >= since_timestamp.replace(microsecond=0)
      )
      and (until_timestamp is None or row['timestamp'] <= until_timestamp)
    ]
    if not rows:
      message = 'Cannot fetch funding rate history for market BTC/USD-PERP'
      raise ClientApiError(400, {'message': message})
    return {'market': 'BTC/USD-PERP', 'funding_rate_history': rows[-100:]}


class FakeStreams:
  """The public channels. Every subscription reads from the same `messages`."""

  def __init__(self):
    self.subscribed: list[str] = []
    """The symbol of every subscription made."""
    self.unsubscribed: list[str] = []
    """The symbol of every subscription ended."""
    self.messages: asyncio.Queue[OrderBookMessage | Exception] = asyncio.Queue()
    """What the channel pushes; an exception drops the connection."""
    self.connect_errors: list[Exception] = []
    """What the next subscriptions raise, in order."""

  def order_book(
    self, market_symbol: str
  ) -> StreamManager[OrderBookMessage, None, None]:
    """Subscribe to the book of one market."""

    async def pushed():
      """Yield each message put in the queue."""
      while True:
        message = await self.messages.get()
        if isinstance(message, Exception):
          raise message
        yield message

    async def unsubscribe():
      """Record the end of the subscription."""
      self.unsubscribed.append(market_symbol)

    async def connect() -> Stream[OrderBookMessage, None, None]:
      """Record the subscription, and fail it if a test said so."""
      if self.connect_errors:
        raise self.connect_errors.pop(0)
      self.subscribed.append(market_symbol)
      return Stream(reply=None, stream=pushed(), unsubscribe=unsubscribe)

    return StreamManager(connect)


def open_order(
  *,
  id: str = '9001',
  market: str = 'BTC/USD',
  side: Literal['0', '1'] = '0',
  price: Decimal | None = Decimal(10000),
  size: Decimal = Decimal('0.01'),
  left: Decimal | None = None,
) -> OpenOrder:
  """A made-up resting order, of which `left` has not executed (all of it if `None`)."""
  return {
    'id': id,
    'datetime': datetime.now(timezone.utc),
    'type': side,
    'market': market,
    'price': price,
    'amount': size if left is None else left,
    'amount_at_create': size,
  }


def order_event(
  *,
  id: str = '9001',
  event: str = 'order_created',
  side: Literal[0, 1] = 0,
  subtype: int = 0,
  price: Decimal = Decimal(10000),
  size: Decimal = Decimal('0.01'),
) -> OrderEvent:
  """A made-up event of an order, with nothing executed."""
  now = datetime.now(timezone.utc)
  return {
    'event': event,
    'event_id': f'{event}-{id}',
    'order_source': 'orderbook',
    'data': {
      'id': int(id),
      'id_str': id,
      'order_type': side,
      'order_subtype': subtype,
      'datetime': now,
      'microtimestamp': now,
      'amount': size,
      'amount_str': size,
      'amount_traded': Decimal(0),
      'amount_at_create': size,
      'price': price,
      'price_str': price,
    },
  }


def not_found() -> ClientBadRequest:
  """Bitstamp's error for an unknown order, which comes with HTTP status 200."""
  body = {'status': 'error', 'reason': 'Order not found.', 'response_code': '404.002'}
  return ClientBadRequest(200, body, code='404.002')


def symbol_of(market: str) -> str:
  """The symbol of a market of the fixtures, by its name."""
  return market.replace('/', '').lower()


class FakePrivate:
  """The operations on the account. Replies are made up, except the rates; a
  test can change them.

  An order sent becomes a row of `statuses`, where the lookups and cancels find it.
  """

  def __init__(self):
    self.requests: list[tuple[str, dict[str, object]]] = []
    """Every operation requested, in order, with the arguments that were given."""
    self.errors: defaultdict[str, list[Exception | None]] = defaultdict(list)
    """What the next requests of an operation raise, in order, without any effect; `None`
    lets one through."""
    self.lost: list[Exception] = []
    """What the next orders raise, in order, although Bitstamp has placed them."""
    self.trading_fees = recorded('trading_fee', MarketTradingFees)
    self.balances: list[AccountBalance] = [
      {
        'currency': 'usd',
        'total': Decimal(1000),
        'available': Decimal(900),
        'reserved': Decimal(100),
      },
      {
        'currency': 'btc',
        'total': Decimal('0.5'),
        'available': Decimal('0.4'),
        'reserved': Decimal('0.1'),
      },
    ]
    self.open: list[OpenOrder] = []
    """The resting orders. An order sent is not added, as the real list can be late."""
    self.events: list[OrderEvent] = []
    """The order events of the last 24 hours, whatever the market asked for."""
    self.statuses: list[OrderStatus] = []
    """Every order that a lookup finds."""
    self.executes = Decimal(0)
    """How much of the next orders executes at once, at most their size."""
    self.cancel_status = 'Canceled'
    """The answer to a cancel; with another one, the order stays as it is."""
    self.cancels_all = True
    """Whether `cancel_market_orders` cancels every order."""

  def request(self, operation: str, **arguments: object):
    """Record a request, and fail it if a test said so."""
    given = {name: value for name, value in arguments.items() if value is not None}
    self.requests.append((operation, given))
    if (errors := self.errors[operation]) and (error := errors.pop(0)) is not None:
      raise error

  def requested(self, operation: str) -> list[dict[str, object]]:
    """The arguments of every request of one operation."""
    return [arguments for name, arguments in self.requests if name == operation]

  async def trading_fee(self, market_symbol: str) -> MarketTradingFees:
    """The rates in one market."""
    self.request('trading_fee', market_symbol=market_symbol)
    return self.trading_fees

  async def account_balances(self) -> list[AccountBalance]:
    """Every balance."""
    self.request('account_balances')
    return self.balances

  async def buy_limit(
    self,
    *,
    market_symbol: str,
    price: Decimal,
    amount: Decimal,
    client_order_id: str | None = None,
    ioc_order: bool | None = None,
    moc_order: bool | None = None,
  ) -> PlacedOrder:
    """Place an order to buy."""
    self.request(
      'buy_limit',
      market_symbol=market_symbol,
      price=price,
      amount=amount,
      client_order_id=client_order_id,
      ioc_order=ioc_order,
      moc_order=moc_order,
    )
    return self.place(
      '0', market_symbol, price, amount, client_order_id, immediate=bool(ioc_order)
    )

  async def sell_limit(
    self,
    *,
    market_symbol: str,
    price: Decimal,
    amount: Decimal,
    client_order_id: str | None = None,
    ioc_order: bool | None = None,
    moc_order: bool | None = None,
  ) -> PlacedOrder:
    """Place an order to sell."""
    self.request(
      'sell_limit',
      market_symbol=market_symbol,
      price=price,
      amount=amount,
      client_order_id=client_order_id,
      ioc_order=ioc_order,
      moc_order=moc_order,
    )
    return self.place(
      '1', market_symbol, price, amount, client_order_id, immediate=bool(ioc_order)
    )

  def place(
    self,
    side: Literal['0', '1'],
    market_symbol: str,
    price: Decimal,
    amount: Decimal,
    client_order_id: str | None,
    *,
    immediate: bool,
  ) -> PlacedOrder:
    """Place an order, execute what `executes` says, and answer unless the reply is lost."""
    markets = ('BTC/USD', 'EUR/USD', 'ATOM/USD')
    market = next(name for name in markets if symbol_of(name) == market_symbol)
    base = market.split('/')[0].lower()
    filled = min(self.executes, amount)
    now = datetime.now(timezone.utc)
    execution = cast(
      OrderTransaction,
      {
        'tid': 1,
        'price': price,
        'fee': Decimal(0),
        'datetime': now,
        'type': 2,
        base: str(filled),
        'usd': str(filled * price),
      },
    )
    id = 9001 + len(self.statuses)
    if filled == amount:
      status = 'Finished'
    else:
      status = 'Canceled' if immediate else 'Open'
    self.statuses.append(
      {
        'id': id,
        'datetime': now.replace(microsecond=0),
        'type': side,
        'status': status,
        'market': market,
        'amount_remaining': amount - filled,
        'transactions': [execution] if filled else [],
        'client_order_id': client_order_id,
      }
    )
    if self.lost:
      raise self.lost.pop(0)
    return {
      'id': str(id),
      'market': market,
      'datetime': now,
      'type': side,
      'price': price,
      'amount': amount,
      'client_order_id': client_order_id,
    }

  def find(self, query: StatusRequest | CancelRequest) -> OrderStatus:
    """The order that a request names, or Bitstamp's error for an unknown one."""
    for row in self.statuses:
      if 'id' in query:
        found = str(row['id']) == query['id']
      else:
        found = row.get('client_order_id') == query['client_order_id']
      if found:
        return row
    raise not_found()

  async def order_status(self, order_query: StatusRequest) -> OrderStatus:
    """One order, by either ID."""
    self.request('order_status', **order_query)
    return self.find(order_query)

  async def market_open_orders(self, market_symbol: str) -> list[OpenOrder]:
    """The resting orders of one market."""
    self.request('market_open_orders', market_symbol=market_symbol)
    return [row for row in self.open if symbol_of(row['market']) == market_symbol]

  async def account_order_data(
    self,
    *,
    market: str,
    order_source: Literal['orderbook', 'stop_order', 'tokenized_securities'],
  ) -> list[OrderEvent]:
    """The recent order events."""
    self.request('account_order_data', market=market, order_source=order_source)
    return self.events

  async def cancel_order(self, cancel_request: CancelRequest) -> CanceledOrder:
    """Cancel one order; one that is not open is not found."""
    self.request('cancel_order', **cancel_request)
    row = self.find(cancel_request)
    if row['status'] != 'Open':
      raise not_found()
    if self.cancel_status == 'Canceled':
      row['status'] = 'Canceled'
    return {'status': self.cancel_status, 'id': row['id'], 'market': row['market']}

  async def cancel_market_orders(self, market_symbol: str) -> CanceledOrders:
    """Cancel every order of one market."""
    self.request('cancel_market_orders', market_symbol=market_symbol)
    reply: CanceledOrders = {'canceled': [], 'success': self.cancels_all}
    for row in self.statuses:
      if row['status'] == 'Open' and symbol_of(row['market']) == market_symbol:
        if self.cancels_all:
          row['status'] = 'Canceled'
          reply['canceled'].append(
            {
              'id': row['id'],
              'market': row['market'],
              'type': int(row['type']),
              'amount': row['amount_remaining'],
            }
          )
    return reply


class FakeSections:
  """The sections of `client.streams`."""

  def __init__(self):
    self.public = FakeStreams()


class Fake:
  """The parts of the client that the package uses."""

  def __init__(self):
    self.client = SimpleNamespace(
      credentials=Credentials(api_key='made-up', api_secret='made-up')
    )
    """The transport; without `credentials` the client is public."""
    self.market = FakeMarket()
    self.streams = FakeSections()
    self.private = FakePrivate()
    """Every operation on the account; the client's sections below lead to it."""
    self.account = SimpleNamespace(fees=self.private, balances=self.private)
    self.orders = self.private


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch):
  """Fail any test that opens a connection, and hide the keys of the environment."""

  def refuse(*args: object, **kwargs: object) -> NoReturn:
    """Stand in for the network."""
    raise AssertionError('A test tried to open a connection')

  monkeypatch.setattr(socket, 'getaddrinfo', refuse)
  monkeypatch.setattr(socket.socket, 'connect', refuse)
  monkeypatch.delenv('BITSTAMP_API_KEY', raising=False)
  monkeypatch.delenv('BITSTAMP_API_SECRET', raising=False)


@pytest.fixture
def fake() -> Fake:
  """A client of one account, answering with the recorded and the made-up replies."""
  return Fake()


@pytest.fixture
def venue(fake: Fake) -> BitstampMarket:
  """The venue over `fake`."""
  return BitstampMarket(shared=Shared(client=cast(Bitstamp, fake)))


@pytest.fixture
def book_message() -> OrderBookMessage:
  """A recorded snapshot of `BTC/USD-PERP`, with 100 levels per side."""
  return recorded('order_book_message', OrderBookMessage)
