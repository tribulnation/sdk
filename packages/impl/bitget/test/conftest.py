"""A small in-memory Bitget Unified Trading Account venue for perpetual trading tests.

Signed REST over `httpx.MockTransport`: it verifies every `ACCESS-SIGN`, matches
orders against a fixed book of one USDT-margined perpetual, keeps the position and
the resting orders, and answers the UTA v3 trading and account endpoints the SDK
calls, so the order lifecycle can be exercised end to end without the venue.
"""

from typing_extensions import Any, Literal
from dataclasses import dataclass, field, replace
from decimal import Decimal
from urllib.parse import parse_qsl, urlsplit
import base64
import hashlib
import hmac
import itertools
import json
import time

import httpx
import pytest
from typed_bitget import Bitget
from typed_core.http import HttpClient

from tribulnation.bitget.core import SdkMixin
from tribulnation.bitget.market.impl import Cache
from tribulnation.bitget.market import BitgetMarket, MarginMarket, SpotMarket
from tribulnation.bitget.market.impl.parse import MARGIN, PerpProduct, Product
from tribulnation.bitget.market.perp_market import PerpMarket

ACCESS_KEY = 'fake-access'
SECRET = 'fake-secret'
PASSPHRASE = 'fake-passphrase'
SYMBOL = 'IOTXUSDT'
NOW = '1794831592000'

CONTRACT: dict[str, Any] = {
  'symbol': SYMBOL,
  'baseCoin': 'IOTX',
  'quoteCoin': 'USDT',
  'symbolType': 'perpetual',
  'maxLever': Decimal(50),
}


def signature(prehash: str) -> str:
  """The signature Bitget expects, computed independently of the client."""
  mac = hmac.new(SECRET.encode(), prehash.encode(), hashlib.sha256)
  return base64.b64encode(mac.digest()).decode()


@dataclass
class Resting:
  """An order the venue knows."""

  id: str
  client_oid: str
  side: str
  price: Decimal
  qty: Decimal
  tif: str
  filled: Decimal = Decimal(0)
  status: str = 'new'
  category: str = 'USDT-FUTURES'
  symbol: str = SYMBOL

  def info(self) -> dict[str, Any]:
    """As `order-info` answers it."""
    return {
      'orderId': self.id,
      'clientOid': self.client_oid,
      'category': self.category,
      'symbol': self.symbol,
      'orderType': 'limit',
      'side': self.side,
      'price': str(self.price),
      'qty': str(self.qty),
      'amount': '0',
      'cumExecQty': str(self.filled),
      'cumExecValue': str(self.filled * self.price),
      'avgPrice': str(self.price if self.filled else 0),
      'timeInForce': self.tif,
      'orderStatus': self.status,
      'posSide': '',
      'holdMode': 'one_way_mode',
      'reduceOnly': 'NO',
      'feeDetail': [],
      'cancelReason': '',
      'execType': 'normal',
      'stpMode': 'none',
      'createdTime': NOW,
      'updatedTime': NOW,
    }

  def unfilled(self) -> dict[str, Any]:
    """As `unfilled-orders` lists it."""
    info = self.info()
    keys = (
      'orderId clientOid category symbol orderType side price qty cumExecQty '
      'avgPrice orderStatus createdTime updatedTime'
    ).split()
    return {k: info[k] for k in keys}


@dataclass
class FakeBitget:
  """The venue's state, and its REST side."""

  bid: Decimal = Decimal('0.002405')
  ask: Decimal = Decimal('0.002409')
  depth: Decimal = Decimal(10000)
  """Size available at the best bid and at the best ask."""
  position: Decimal = Decimal(0)
  product: Product = 'USDT-FUTURES'
  symbol: str = SYMBOL
  """The one contract it trades."""
  ledger: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
  """The rows `account/financial-records` lists."""
  fills: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
  """The rows `trade/fills` lists, of every category and symbol."""
  fee_rates: dict[str, list[dict[str, str]]] = field(
    default_factory=dict[str, list[dict[str, str]]]
  )
  """The rows `account/all-fee-rate` lists, by category."""
  orders: dict[str, Resting] = field(default_factory=dict[str, Resting])
  symbol_configs: list[dict[str, str]] = field(
    default_factory=lambda: [
      {
        'category': 'USDT-FUTURES',
        'symbol': SYMBOL,
        'marginMode': 'crossed',
        'leverage': '5',
      }
    ]
  )
  reject_code: str | None = None
  """An error code `place-order` answers instead of placing, when set."""
  reject_msg: str = 'refused'
  """The message sent with `reject_code`."""
  info_failure: Literal['network', 'api'] | None = None
  """How `order-info` fails, when set: a dropped connection or an error code."""
  requests: list[tuple[str, str, dict[str, Any]]] = field(
    default_factory=list[tuple[str, str, dict[str, Any]]]
  )
  ids: 'itertools.count[int]' = field(default_factory=lambda: itertools.count(1001))

  def transport(self) -> httpx.MockTransport:
    """The REST side."""
    return httpx.MockTransport(self.handle)

  def handle(self, request: httpx.Request) -> httpx.Response:
    """Verify the signature and answer one request."""
    url = urlsplit(str(request.url))
    body = request.content.decode()
    path = url.path + (f'?{url.query}' if url.query else '')
    headers = request.headers
    assert headers['ACCESS-KEY'] == ACCESS_KEY
    assert headers['ACCESS-PASSPHRASE'] == PASSPHRASE
    prehash = f'{headers["ACCESS-TIMESTAMP"]}{request.method}{path}{body}'
    assert headers['ACCESS-SIGN'] == signature(prehash), 'bad signature'
    params: dict[str, Any] = json.loads(body) if body else dict(parse_qsl(url.query))
    endpoint = url.path.removeprefix('/api/v3/')
    self.requests.append((request.method, endpoint, params))
    match endpoint:
      case 'account/financial-records':
        return self.financial_records(params)
      case 'account/all-fee-rate':
        return self.answer(self.fee_rates[params['category']])
      case 'trade/fills':
        rows = [
          f
          for f in self.fills
          if f['category'] == params['category']
          and int(params['startTime'])
          <= int(f['createdTime'])
          <= int(params['endTime'])
        ]
        return self.answer({'list': rows or None, 'cursor': None})
      case 'trade/place-order':
        return self.place(params)
      case 'trade/order-info':
        return self.order_info(params['orderId'])
      case 'trade/cancel-order':
        return self.cancel(params['orderId'])
      case 'trade/cancel-symbol-order':
        rows = [
          self.cancel_one(o)
          for o in list(self.orders.values())
          if o.status in ('new', 'partially_filled')
        ]
        if not rows:
          return self.error('25204', 'Order does not exist')
        return self.answer({'list': rows})
      case 'trade/modify-order':
        return self.modify(params)
      case 'trade/unfilled-orders':
        assert (params['category'], params['symbol']) == (self.product, self.symbol)
        rows = [
          o.unfilled()
          for o in self.orders.values()
          if o.status in ('new', 'partially_filled')
        ]
        return self.answer({'list': rows, 'cursor': None})
      case 'account/settings':
        return self.answer(self.settings())
      case 'account/set-leverage':
        return self.set_leverage(params)
      case 'account/assets':
        return self.answer(ASSETS)
      case 'position/current-position':
        assert (params['category'], params['symbol']) == (self.product, self.symbol)
        return self.answer({'list': self.positions()})
      case _:
        raise AssertionError(f'unexpected request {request.method} {url.path}')

  def set_leverage(self, params: dict[str, Any]) -> httpx.Response:
    """Set a symbol's cross leverage, replacing its cross row."""
    assert params['category'] == self.product and params['marginMode'] == 'crossed'
    self.symbol_configs[:] = [
      c
      for c in self.symbol_configs
      if not (c['symbol'] == params['symbol'] and c['marginMode'] == 'crossed')
    ]
    self.symbol_configs.append(
      {
        'category': self.product,
        'symbol': params['symbol'],
        'marginMode': 'crossed',
        'leverage': params['leverage'],
      }
    )
    return self.answer('success')

  def financial_records(self, params: dict[str, Any]) -> httpx.Response:
    """The ledger rows of one category and type inside the window."""
    rows = [
      r
      for r in self.ledger
      if r['category'] == params['category']
      and r['type'] == params['type']
      and int(params['startTime']) <= int(r['ts']) <= int(params['endTime'])
    ]
    return self.answer({'list': rows or None, 'cursor': None})

  def answer(self, data: Any) -> httpx.Response:
    """A successful envelope."""
    return httpx.Response(
      200, json={'code': '00000', 'msg': 'success', 'requestTime': 1, 'data': data}
    )

  def error(self, code: str, msg: str) -> httpx.Response:
    """An error envelope, sent with HTTP 400 as Bitget does."""
    return httpx.Response(
      400, json={'code': code, 'msg': msg, 'requestTime': 1, 'data': None}
    )

  def place(self, params: dict[str, Any]) -> httpx.Response:
    """Place an order: match what crosses, rest the rest unless immediate."""
    if self.reject_code is not None:
      return self.error(self.reject_code, self.reject_msg)
    assert (params['category'], params['symbol']) == (self.product, self.symbol)
    assert params['orderType'] == 'limit' and params['marginMode'] == 'crossed'
    order = Resting(
      id=str(next(self.ids)),
      client_oid=params.get('clientOid', ''),
      side=params['side'],
      price=Decimal(params['price']),
      qty=Decimal(params['qty']),
      tif=params['timeInForce'],
      category=self.product,
      symbol=self.symbol,
    )
    self.orders[order.id] = order
    crosses = (
      order.price >= self.ask if order.side == 'buy' else order.price <= self.bid
    )
    if crosses and order.tif == 'post_only':
      order.status = 'cancelled'
    elif crosses:
      self.execute(order, min(order.qty, self.depth))
    if order.tif in ('ioc', 'fok') and order.status not in ('filled', 'cancelled'):
      order.status = 'cancelled'
    return self.answer({'orderId': order.id, 'clientOid': order.client_oid})

  def execute(self, order: Resting, qty: Decimal):
    """Fill `qty` of `order`."""
    order.filled += qty
    self.position += qty if order.side == 'buy' else -qty
    order.status = 'filled' if order.filled == order.qty else 'partially_filled'

  def order_info(self, id: str) -> httpx.Response:
    """One order's state, or Bitget's not-found code."""
    if self.info_failure == 'network':
      raise httpx.ConnectError('connection reset')
    if self.info_failure == 'api':
      return self.error('50000', 'system error')
    if (order := self.orders.get(id)) is None:
      return self.error('25204', 'Order does not exist')
    return self.answer(order.info())

  def cancel_one(self, order: Resting) -> dict[str, str]:
    """Cancel a resting order."""
    order.status = 'cancelled'
    return {'orderId': order.id, 'clientOid': order.client_oid}

  def cancel(self, id: str) -> httpx.Response:
    """Cancel one order, if it rests."""
    order = self.orders.get(id)
    if order is None or order.status not in ('new', 'partially_filled'):
      return self.error('25204', 'Order does not exist')
    return self.answer(self.cancel_one(order))

  def modify(self, params: dict[str, Any]) -> httpx.Response:
    """Modify a resting order in place: Bitget answers a new order ID."""
    old = self.orders.get(params['orderId'])
    if old is None or old.status not in ('new', 'partially_filled'):
      return self.error('25204', 'Order does not exist')
    old.status = 'cancelled'
    new = replace(
      old,
      id=str(next(self.ids)),
      price=Decimal(params.get('price', old.price)),
      qty=Decimal(params.get('qty', old.qty)),
      filled=Decimal(0),
      status='new',
    )
    self.orders[new.id] = new
    return self.answer({'orderId': new.id, 'clientOid': new.client_oid})

  def settings(self) -> dict[str, Any]:
    """The account settings: unified, one-way."""
    return {
      'uid': '1',
      'accountMode': 'unified',
      'assetMode': 'multi_assets',
      'accountLevel': 'advanced',
      'holdMode': 'one_way_mode',
      'stpMode': 'none',
      'symbolConfigList': self.symbol_configs,
      'coinConfigList': [],
    }

  def positions(self) -> list[dict[str, Any]] | None:
    """The one-way position, if any."""
    if self.position == 0:
      return None
    return [
      {
        'category': self.product,
        'symbol': self.symbol,
        'marginCoin': 'USDC' if self.product == 'USDC-FUTURES' else 'USDT',
        'holdMode': 'one_way_mode',
        'posSide': 'long' if self.position > 0 else 'short',
        'marginMode': 'crossed',
        'positionBalance': '1',
        'available': str(abs(self.position)),
        'frozen': '0',
        'total': str(abs(self.position)),
        'leverage': '5',
        'curRealisedPnl': '0',
        'avgPrice': str(self.ask),
        'positionStatus': 'normal',
        'unrealisedPnl': '0',
        'liquidationPrice': '0',
        'mmr': '0',
        'profitRate': '0',
        'markPrice': str(self.bid),
        'breakEvenPrice': '0',
        'totalFunding': '0',
        'openFeeTotal': '0',
        'closeFeeTotal': '0',
        'createdTime': NOW,
        'updatedTime': NOW,
      }
    ]


ASSETS: dict[str, Any] = {
  'accountEquity': '1010',
  'usdtEquity': '1010',
  'btcEquity': '0.01',
  'unrealisedPnl': '0',
  'usdtUnrealisedPnl': '0',
  'btcUnrealizedPnl': '0',
  'effEquity': '1000',
  'mmr': '20',
  'imr': '200',
  'mgnRatio': '0.02',
  'positionMgnRatio': '0',
  'positionValue': '1000',
  'leverage': '1',
  'assets': [],
}
"""A pool with 1000 USD of effective equity, 200 of it initial margin in use."""


def market_on(
  fake: FakeBitget, *, uta: bool = True, product: PerpProduct = 'USDT-FUTURES'
) -> PerpMarket:
  """A market whose client talks to `fake`."""
  http = HttpClient()
  http._client = httpx.AsyncClient(transport=fake.transport())  # type: ignore[attr-defined]
  client = Bitget.new(
    access_key=ACCESS_KEY, secret_key=SECRET, passphrase=PASSPHRASE, http=http
  )
  cache = Cache(
    account_id='bg',
    perp={product: {fake.symbol: {**CONTRACT, 'symbol': fake.symbol}}},  # type: ignore[dict-item]
    read_at={product: time.monotonic()},
  )
  return PerpMarket(
    account=SdkMixin(client=client, uta=uta),
    cache=cache,
    symbol=fake.symbol,
    perp_product=product,
  )


@pytest.fixture
def fake() -> FakeBitget:
  """A fresh venue."""
  return FakeBitget()


@pytest.fixture
def market(fake: FakeBitget) -> PerpMarket:
  """A UTA market on the fake venue."""
  return market_on(fake)


@pytest.fixture
def classic_market(fake: FakeBitget) -> PerpMarket:
  """A Classic-account market on the fake venue."""
  return market_on(fake, uta=False)


@pytest.fixture
def usdc_fake() -> FakeBitget:
  """A fresh venue trading `ENAPERP`, margined in USDC, with no leverage set."""
  return FakeBitget(product='USDC-FUTURES', symbol='ENAPERP', symbol_configs=[])


@pytest.fixture
def enaperp(usdc_fake: FakeBitget) -> PerpMarket:
  """`ENAPERP` on a Unified Trading Account."""
  return market_on(usdc_fake, product='USDC-FUTURES')


@pytest.fixture
def classic_enaperp(usdc_fake: FakeBitget) -> PerpMarket:
  """`ENAPERP` on a Classic account."""
  return market_on(usdc_fake, uta=False, product='USDC-FUTURES')


# --- Spot margin (UTA `MARGIN` category) -------------------------------------------
# The pool keeps per-coin balances the way Bitget reported them live on 2026-11-21: a
# resting margin sell auto-borrows the base it lacks at placement and locks it,
# leaving `balance` (net of debt, excluding what is locked) at minus the borrow, and
# buys repay debt first (`repayMode: auto`).

PAIR = 'LITUSDT'
INSTRUMENT: dict[str, Any] = {
  'symbol': PAIR,
  'category': 'MARGIN',
  'baseCoin': 'LIT',
  'quoteCoin': 'USDT',
  'symbolType': 'crypto',
  'areaSymbol': None,
  'buyLimitPriceRatio': '0.1',
  'sellLimitPriceRatio': '0.1',
  'minOrderQty': '0.01',
  'maxOrderQty': '0',
  'pricePrecision': '4',
  'quantityPrecision': '2',
  'quotePrecision': '6',
  'minOrderAmount': '1',
  'status': 'online',
  'maintainTime': '',
  'launchTime': '1768487400000',
}
"""The live `MARGIN` row of LITUSDT (2026-11-21), trimmed; numbers as strings."""


@dataclass
class Coin:
  """One coin of the unified pool: free holding, locked in orders, borrowed."""

  free: Decimal = Decimal(0)
  locked: Decimal = Decimal(0)
  debt: Decimal = Decimal(0)

  def repay(self):
    """Auto-repay: free coins pay debt first."""
    paid = min(self.free, self.debt)
    self.free -= paid
    self.debt -= paid

  def row(self, coin: str) -> dict[str, str]:
    """As `account/assets` lists it: `balance` is net of debt and excludes `locked`."""
    balance = self.free - self.debt
    return {
      'coin': coin,
      'equity': str(balance),
      'usdValue': str(balance),
      'balance': str(balance),
      'available': str(self.free),
      'debt': str(self.debt),
      'locked': str(self.locked),
      'bonus': '0',
    }


@dataclass
class FakeMargin(FakeBitget):
  """`FakeBitget`, trading the `MARGIN` category of one spot pair on a unified pool."""

  product: Product = MARGIN
  symbol: str = PAIR
  bid: Decimal = Decimal('2.3000')
  ask: Decimal = Decimal('2.3010')
  lit: Coin = field(default_factory=Coin)
  usdt: Coin = field(default_factory=lambda: Coin(free=Decimal(1000)))

  def handle(self, request: httpx.Request) -> httpx.Response:
    """Serve the margin catalogue and the pool, else the base fake."""
    path = request.url.path.removeprefix('/api/v3/')
    if path == 'market/instruments':
      self.requests.append((request.method, path, dict(request.url.params)))
      return self.answer([INSTRUMENT])
    if path == 'account/info':  # Only asked by `classic_venue`: its mode is unknown.
      self.requests.append((request.method, path, {}))
      return self.error('40085', 'You are in Classic Account mode')
    if path == 'account/assets':
      self.requests.append((request.method, path, {}))
      rows = [self.lit.row('LIT'), self.usdt.row('USDT')]
      return self.answer({**ASSETS, 'assets': rows})
    return super().handle(request)

  def place(self, params: dict[str, Any]) -> httpx.Response:
    """Place a margin order: a sell borrows the base it lacks and locks it."""
    assert params['category'] == 'MARGIN' and params['symbol'] == PAIR
    assert 'marginMode' not in params and 'reduceOnly' not in params
    order = Resting(
      id=str(next(self.ids)),
      client_oid=params.get('clientOid', ''),
      side=params['side'],
      price=Decimal(params['price']),
      qty=Decimal(params['qty']),
      tif=params['timeInForce'],
    )
    self.orders[order.id] = order
    crosses = (
      order.price >= self.ask if order.side == 'buy' else order.price <= self.bid
    )
    if crosses and order.tif == 'post_only':
      order.status = 'cancelled'
      return self.answer({'orderId': order.id, 'clientOid': order.client_oid})
    if order.side == 'sell':
      self.lit.debt += max(order.qty - self.lit.free, Decimal(0))
      self.lit.free = max(self.lit.free - order.qty, Decimal(0))
      self.lit.locked += order.qty
    if crosses:
      self.execute(order, min(order.qty, self.depth))
    if order.tif in ('ioc', 'fok') and order.status not in ('filled', 'cancelled'):
      self.release(order)
    return self.answer({'orderId': order.id, 'clientOid': order.client_oid})

  def execute(self, order: Resting, qty: Decimal):
    """Fill `qty` of `order`, moving coins and repaying debt."""
    super().execute(order, qty)
    if order.side == 'sell':
      self.lit.locked -= qty
      self.usdt.free += qty * order.price
    else:
      self.usdt.free -= qty * order.price
      self.lit.free += qty
      self.lit.repay()

  def fill(self, id: str):
    """The book trades through resting order `id`, filling it whole."""
    order = self.orders[id]
    self.execute(order, order.qty - order.filled)

  def release(self, order: Resting):
    """Cancel `order`, returning a sell's locked base (which then repays its debt)."""
    order.status = 'cancelled'
    if order.side == 'sell':
      rest = order.qty - order.filled
      self.lit.locked -= rest
      self.lit.free += rest
      self.lit.repay()

  def cancel_one(self, order: Resting) -> dict[str, str]:
    """Cancel a resting order."""
    self.release(order)
    return {'orderId': order.id, 'clientOid': order.client_oid}


def venue_on(
  fake: FakeMargin, *, uta: bool | None = True, public: bool = False
) -> BitgetMarket:
  """A venue whose client talks to `fake`."""
  http = HttpClient()
  http._client = httpx.AsyncClient(transport=fake.transport())  # type: ignore[attr-defined]
  client = Bitget.new(
    access_key=ACCESS_KEY,
    secret_key=SECRET,
    passphrase=PASSPHRASE,
    public=public,
    http=http,
  )
  return BitgetMarket(account=SdkMixin(client=client, uta=uta), cache=Cache('bg'))


@pytest.fixture
def margin_fake() -> FakeMargin:
  """A fresh unified pool with 1000 USDT and no LIT."""
  return FakeMargin()


@pytest.fixture
async def margin(margin_fake: FakeMargin) -> MarginMarket:
  """The LITUSDT margin market, resolved through the venue by its ID."""
  market = await venue_on(margin_fake).market(f'margin:{PAIR}')
  assert isinstance(market, MarginMarket)
  return market


@pytest.fixture
def classic_venue(margin_fake: FakeMargin) -> BitgetMarket:
  """The venue of a Classic account whose mode was not given, so Bitget is asked."""
  return venue_on(margin_fake, uta=None)


@pytest.fixture
def public_venue(margin_fake: FakeMargin) -> BitgetMarket:
  """The venue without credentials."""
  return venue_on(margin_fake, uta=None, public=True)


# --- Spot (UTA `SPOT` category) ----------------------------------------------------

SPOT_SYMBOL: dict[str, Any] = {
  'symbol': PAIR,
  'baseCoin': 'LIT',
  'quoteCoin': 'USDT',
  'minTradeAmount': Decimal('0.01'),
  'maxTradeAmount': Decimal('900000000000000000000'),
  'takerFeeRate': Decimal('0.001'),
  'makerFeeRate': Decimal('0.001'),
  'pricePrecision': 4,
  'quantityPrecision': 2,
  'minTradeUSDT': Decimal('1'),
  'status': 'online',
  'buyLimitPriceRatio': Decimal('0.1'),
  'sellLimitPriceRatio': Decimal('0.1'),
}
"""The public spot row of LITUSDT, narrowed to the fields the mapping reads."""


CLASSIC_LIT: dict[str, str] = {
  'coin': 'LIT',
  'available': '5',
  'frozen': '2',
  'locked': '1',
  'limitAvailable': '0',
  'uTime': NOW,
}
"""A Classic spot wallet row, as `spot/account/assets` lists it."""


@dataclass
class FakeSpot(FakeMargin):
  """`FakeBitget`, trading the `SPOT` category of one pair with owned coins only."""

  product: Product = 'SPOT'
  fee: Decimal = Decimal('0.001')

  def handle(self, request: httpx.Request) -> httpx.Response:
    """Serve a Classic spot wallet and a pool that reports owed coins as unavailable."""
    path = request.url.path
    if path == '/api/v2/spot/account/assets':
      self.requests.append((request.method, path, {}))
      return self.answer([CLASSIC_LIT])
    if path == '/api/v3/account/assets':
      self.requests.append((request.method, 'account/assets', {}))
      rows = [self.lit.row('LIT'), self.usdt.row('USDT')]
      # A live short of 548 LIT read `available` -548 (2026-11-21).
      rows[0]['available'] = str(self.lit.free - self.lit.debt)
      return self.answer({**ASSETS, 'assets': rows})
    return super().handle(request)

  def place(self, params: dict[str, Any]) -> httpx.Response:
    """Place a spot order: what it spends is locked, never borrowed."""
    if self.reject_code is not None:
      return self.error(self.reject_code, self.reject_msg)
    assert params['category'] == 'SPOT' and params['symbol'] == PAIR
    assert params['orderType'] == 'limit'
    assert 'marginMode' not in params and 'reduceOnly' not in params
    order = Resting(
      id=str(next(self.ids)),
      client_oid=params.get('clientOid', ''),
      side=params['side'],
      price=Decimal(params['price']),
      qty=Decimal(params['qty']),
      tif=params['timeInForce'],
    )
    coin, spent = self.spends(order)
    if spent > coin.free:
      return self.error('43012', 'Insufficient balance')
    self.orders[order.id] = order
    coin.free -= spent
    coin.locked += spent
    crosses = (
      order.price >= self.ask if order.side == 'buy' else order.price <= self.bid
    )
    if crosses and order.tif == 'post_only':
      self.release(order)
    elif crosses:
      self.execute(order, min(order.qty, self.depth))
    if order.tif in ('ioc', 'fok') and order.status not in ('filled', 'cancelled'):
      self.release(order)
    return self.answer({'orderId': order.id, 'clientOid': order.client_oid})

  def spends(self, order: Resting) -> tuple[Coin, Decimal]:
    """The coin and amount the unfilled part of `order` locks."""
    rest = order.qty - order.filled
    return (self.usdt, rest * order.price) if order.side == 'buy' else (self.lit, rest)

  def execute(self, order: Resting, qty: Decimal):
    """Fill `qty` of `order`, the fee taken from the coin it delivers."""
    order.filled += qty
    order.status = 'filled' if order.filled == order.qty else 'partially_filled'
    if order.side == 'buy':
      self.usdt.locked -= qty * order.price
      self.lit.free += qty * (1 - self.fee)
    else:
      self.lit.locked -= qty
      self.usdt.free += qty * order.price * (1 - self.fee)

  def release(self, order: Resting):
    """Cancel `order`, unlocking what it had left to spend."""
    coin, rest = self.spends(order)
    coin.locked -= rest
    coin.free += rest
    order.status = 'cancelled'

  def modify(self, params: dict[str, Any]) -> httpx.Response:
    """Modify a resting order in place: a spot order keeps its ID (seen live)."""
    assert params['category'] == 'SPOT'
    order = self.orders.get(params['orderId'])
    if order is None or order.status not in ('new', 'partially_filled'):
      return self.error('25204', 'Order does not exist')
    self.release(order)
    order.price, order.qty = Decimal(params['price']), Decimal(params['qty'])
    coin, spent = self.spends(order)
    coin.free -= spent
    coin.locked += spent
    order.status = 'new'
    return self.answer({'orderId': order.id, 'clientOid': order.client_oid})


def spot_on(fake: FakeSpot, *, uta: bool = True) -> SpotMarket:
  """The LITUSDT spot market of a venue whose client talks to `fake`."""
  venue = venue_on(fake, uta=uta)
  venue.cache.spot = {PAIR: SPOT_SYMBOL}  # type: ignore[dict-item]
  venue.cache.read_at['SPOT'] = time.monotonic()
  return SpotMarket(account=venue.account, cache=venue.cache, symbol=PAIR)


@pytest.fixture
def spot_fake() -> FakeSpot:
  """A fresh unified pool with 1000 USDT and no LIT."""
  return FakeSpot()


@pytest.fixture
def spot(spot_fake: FakeSpot) -> SpotMarket:
  """The LITUSDT spot market on a Unified Trading Account."""
  return spot_on(spot_fake)


@pytest.fixture
def classic_spot(spot_fake: FakeSpot) -> SpotMarket:
  """The LITUSDT spot market on a Classic account."""
  return spot_on(spot_fake, uta=False)
