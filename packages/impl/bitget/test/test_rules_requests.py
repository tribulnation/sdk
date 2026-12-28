"""`rules()` of one market asks Bitget for that market's row, never the whole catalogue.

The catalogue is up to 1.9 MB: parsing it to refresh one market held up every other
market of the process for tens of milliseconds.
"""

from typing_extensions import Any
from dataclasses import dataclass, field
from decimal import Decimal
import asyncio

import httpx
import pytest
from typed_bitget import Bitget
from typed_core.http import HttpClient

from tribulnation.bitget.core import SdkMixin
from tribulnation.bitget.market import (
  BitgetMarket,
  MarginMarket,
  PerpMarket,
  SpotMarket,
)
from tribulnation.sdk.core import ApiError, Context
from tribulnation.sdk.market import Exchange, Market


ROWS: dict[str, dict[str, Any]] = {
  'spot': {
    'symbol': 'BTCUSDT',
    'baseCoin': 'BTC',
    'quoteCoin': 'USDT',
    'minTradeAmount': '0',
    'maxTradeAmount': '900000000000000000000',
    'takerFeeRate': '0.002',
    'makerFeeRate': '0.002',
    'pricePrecision': '2',
    'quantityPrecision': '6',
    'quotePrecision': '8',
    'status': 'online',
    'minTradeUSDT': '1',
    'buyLimitPriceRatio': '0.02',
    'sellLimitPriceRatio': '0.02',
    'areaSymbol': 'no',
    'orderQuantity': '200',
    'openTime': '1532454360000',
    'offTime': '',
    'maxLimitOrderValue': '20000000',
    'maxMarketOrderValue': '1000000',
  },
  'margin': {
    'symbol': 'BTCUSDT',
    'category': 'MARGIN',
    'baseCoin': 'BTC',
    'quoteCoin': 'USDT',
    'symbolType': 'crypto',
    'fullName': 'Bitcoin',
    'instrumentType': 'crypto',
    'marketRegion': None,
    'isin': None,
    'buyLimitPriceRatio': '0.02',
    'sellLimitPriceRatio': '0.02',
    'minOrderQty': '0.000001',
    'maxOrderQty': '0',
    'pricePrecision': '2',
    'quantityPrecision': '6',
    'quotePrecision': '8',
    'minOrderAmount': '1',
    'maxMarketOrderAmount': '1000000',
    'maxSymbolOrderNum': '',
    'maxProductOrderNum': '400',
    'maxPositionNum': '200',
    'status': 'online',
    'maintainTime': '',
    'areaSymbol': None,
    'launchTime': '1532454360000',
  },
  'usdt': {
    'symbol': 'BTCUSDT',
    'baseCoin': 'BTC',
    'quoteCoin': 'USDT',
    'buyLimitPriceRatio': '0.05',
    'sellLimitPriceRatio': '0.05',
    'feeRateUpRatio': '0.005',
    'makerFeeRate': '0.0002',
    'takerFeeRate': '0.0006',
    'openCostUpRatio': '0.01',
    'supportMarginCoins': ['USDT'],
    'minTradeNum': '0.0001',
    'priceEndStep': '1',
    'volumePlace': '4',
    'pricePlace': '1',
    'sizeMultiplier': '0.0001',
    'symbolType': 'perpetual',
    'minTradeUSDT': '5',
    'maxSymbolOrderNum': '200',
    'maxProductOrderNum': '1000',
    'maxPositionNum': '200',
    'symbolStatus': 'normal',
    'offTime': '-1',
    'limitOpenTime': '-1',
    'deliveryTime': '',
    'deliveryStartTime': '',
    'deliveryPeriod': '',
    'launchTime': '',
    'fundInterval': '8',
    'minLever': '1',
    'maxLever': '200',
    'posLimit': '0.2',
    'maintainTime': '',
    'openTime': '',
    'maxMarketOrderQty': '220',
    'maxOrderQty': '1200',
    'isRwa': 'NO',
  },
}
"""The live BTCUSDT row of each exchange's catalogue (2026-12-28), as sent."""


@dataclass
class FakeCatalogue:
  """Bitget's public catalogues of one product, listing `rows` by symbol."""

  row: dict[str, Any]
  rows: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
  asked: list[str | None] = field(default_factory=list[str | None])
  """The symbol of each request, `None` for the whole catalogue."""
  down: bool = False
  unlisted: tuple[str, str] = ('40034', 'Parameter does not exist')
  """The code and message for a symbol it does not list."""

  def list(self, symbol: str, **changes: str):
    self.rows[symbol] = {**self.row, 'symbol': symbol, **changes}

  def handle(self, request: httpx.Request) -> httpx.Response:
    symbol = request.url.params.get('symbol')
    self.asked.append(symbol)
    if self.down:
      return self.answer('40808', 'Parameter error')
    if symbol is None:
      return self.answer(data=list(self.rows.values()))
    if symbol.upper() in self.rows:  # As Bitget does, whatever the case asked for.
      return self.answer(data=[self.rows[symbol.upper()]])
    return self.answer(*self.unlisted)

  def answer(
    self, code: str = '00000', msg: str = 'success', data: Any = None
  ) -> httpx.Response:
    body: dict[str, Any] = {
      'code': code,
      'msg': msg,
      'requestTime': 1798479809257,
      'data': data,
    }
    return httpx.Response(200 if code == '00000' else 400, json=body)


@dataclass
class Case:
  """One exchange over a fake catalogue."""

  id: str
  fake: FakeCatalogue
  market: type[SpotMarket] | type[MarginMarket] | type[PerpMarket]
  new_step: dict[str, str]
  """The change to a row that makes its `step_size` 0.1."""
  venue: BitgetMarket = field(init=False)

  def __post_init__(self):
    http = HttpClient()
    http._client = httpx.AsyncClient(  # type: ignore[attr-defined]
      transport=httpx.MockTransport(self.fake.handle)
    )
    client = Bitget.new(public=True, http=http)
    self.venue = BitgetMarket(account=SdkMixin(client=client, uta=True))

  async def exchange(self) -> Exchange:
    return await self.venue.exchange(self.id)

  def direct(self, symbol: str) -> Market:
    """The market built without its exchange, so with no catalogue read."""
    return self.market(
      account=self.venue.account, cache=self.venue.cache, symbol=symbol
    )


MARKETS: dict[str, type[SpotMarket] | type[MarginMarket] | type[PerpMarket]] = {
  'spot': SpotMarket,
  'margin': MarginMarket,
  'usdt': PerpMarket,
}


@pytest.fixture(params=list(MARKETS))
def case(request: pytest.FixtureRequest) -> Case:
  id: str = request.param
  fake = FakeCatalogue(ROWS[id])
  fake.list('AUSDT')
  fake.list('BUSDT')
  new_step = {'sizeMultiplier': '0.1'} if id == 'usdt' else {'quantityPrecision': '1'}
  return Case(id, fake, MARKETS[id], new_step)


async def test_a_refresh_asks_for_one_symbol_and_updates_the_shared_catalogue(
  case: Case,
):
  exchange = await case.exchange()
  a, same, b = [await exchange.market(id) for id in ('AUSDT', 'AUSDT', 'BUSDT')]
  before, other = await a.rules(), await b.rules()
  assert case.fake.asked == [None]
  case.fake.list('AUSDT', **case.new_step)
  assert await a.rules() == before
  after = await a.rules(refetch=True)
  assert after.step_size == Decimal('0.1') != before.step_size
  assert await same.rules() == after
  assert await b.rules() == other
  assert await exchange.markets() == ['AUSDT', 'BUSDT']
  assert case.fake.asked == [None, 'AUSDT']


async def test_a_market_built_directly_never_reads_the_catalogue(case: Case):
  market = case.direct('AUSDT')
  first, second = await asyncio.gather(market.rules(), market.rules())
  assert first == second == await market.rules()
  assert case.fake.asked == ['AUSDT']
  # One row is not the catalogue: listing the markets still reads it.
  assert await (await case.exchange()).markets() == ['AUSDT', 'BUSDT']
  assert case.fake.asked == ['AUSDT', None]


@pytest.mark.parametrize('symbol', ['NEWUSDT', 'ausdt'])
async def test_an_unknown_symbol_raises_as_it_did(case: Case, symbol: str):
  """Bitget refuses it, or answers `ausdt` with the row of `AUSDT`."""
  with pytest.raises(KeyError, match=symbol):
    await case.direct(symbol).rules()
  with pytest.raises(ValueError, match='Unknown Bitget'):
    await (await case.exchange()).market(symbol)


UNLISTED = pytest.mark.parametrize(
  'unlisted',
  [
    ('40034', 'Parameter NEWUSDT does not exist'),
    ('40309', 'The symbol has been removed'),
    ('25100', 'Trading pair NEWUSDT does not exist'),
  ],
  ids=lambda unlisted: unlisted[0],
)
"""Bitget's live answers for unlisted symbols (2026-12-28)."""


@UNLISTED
async def test_a_delisted_symbol_leaves_the_catalogue(
  case: Case, unlisted: tuple[str, str]
):
  case.fake.unlisted = unlisted
  exchange = await case.exchange()
  market = await exchange.market('AUSDT')
  del case.fake.rows['AUSDT']
  with pytest.raises(KeyError, match='AUSDT'):
    await market.rules(refetch=True)
  assert await exchange.markets() == ['BUSDT']


async def test_a_failed_refresh_keeps_the_row(case: Case):
  market = await (await case.exchange()).market('AUSDT')
  before = await market.rules()
  case.fake.down = True
  with pytest.raises(ApiError):
    await market.rules(refetch=True)
  assert await market.rules() == before


async def test_a_market_listed_after_the_catalogue_was_read_is_found(case: Case):
  """Refreshing any market used to read the whole catalogue, new listings included."""
  exchange = await case.exchange()
  await exchange.markets()
  case.fake.list('NEWUSDT')
  assert (await exchange.market('NEWUSDT')).market_id == 'NEWUSDT'
  assert case.fake.asked == [None, 'NEWUSDT']


async def test_listing_the_markets_refreshes_an_old_catalogue(case: Case):
  """A long-lived client that lists its markets sees new ones, and every market's rules
  as they are now, though each `rules(refetch=True)` reads one symbol."""
  exchange = await case.exchange()
  b = await exchange.market('BUSDT')
  before = await b.rules()
  case.fake.list('BUSDT', **case.new_step)
  case.fake.list('NEWUSDT')
  assert await exchange.markets() == ['AUSDT', 'BUSDT']
  for product in case.venue.cache.read_at:
    case.venue.cache.read_at[product] -= 15 * 60 + 1
  assert await b.rules() == before  # Opening or reading a market never reads the list.
  assert (await exchange.market('AUSDT')).market_id == 'AUSDT'
  assert case.fake.asked == [None]
  assert await exchange.markets() == ['AUSDT', 'BUSDT', 'NEWUSDT']
  assert (await b.rules()).step_size == Decimal('0.1')
  assert case.fake.asked == [None, None]


async def test_an_empty_catalogue_is_not_kept(case: Case):
  exchange = await case.exchange()
  rows, case.fake.rows = case.fake.rows, {}
  assert await exchange.markets() == []
  case.fake.rows = rows
  assert await exchange.markets() == ['AUSDT', 'BUSDT']


@UNLISTED
async def test_an_unlisted_symbol_is_an_answer_not_a_failure_to_retry(
  case: Case, unlisted: tuple[str, str]
):
  case.fake.unlisted = unlisted
  exchange = await case.exchange()
  await exchange.markets()
  with Context().retried(ApiError, max_retries=2, base_delay=0).use():
    with pytest.raises(ValueError, match='Unknown Bitget'):
      await exchange.market('NEWUSDT')
  assert case.fake.asked == [None, 'NEWUSDT']
