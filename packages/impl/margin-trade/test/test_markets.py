"""Order placement, price rounding and market metadata mapping, without network calls."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock
from typing_extensions import Any, Callable, Literal

import pytest
import typed_core
from typed_margin_trade.exchange.batch_modify import BatchModify
from typed_margin_trade.exchange.cancel import Cancel
from typed_margin_trade.exchange.order import Order as OrderEndpoint
from typed_margin_trade.exchange.update_leverage import UpdateLeverage
from typed_margin_trade.info.active_asset_data import ActiveAssetDataEndpoint
from typed_margin_trade.info.meta import Meta
from typed_margin_trade.schemas import (
  ActiveAssetData,
  ClearinghouseState,
  FilledOrder,
  L2Book,
  MarginSummary,
  PerpUniverseItem,
  SpotPair,
  SpotToken,
)
from tribulnation.margin_trade import MarginTradeMarket
from tribulnation.margin_trade.core import (
  Pair,
  order_state,
  parse_book,
  tick_size,
)
from tribulnation.margin_trade.market.collateral import cross_collateral
from tribulnation.margin_trade.market.markets import (
  PerpMarket,
  SpotMarket,
  next_settlement,
)
from tribulnation.sdk.core import ApiError, OrderNotFound, OrderRejected
from tribulnation.sdk.market import (
  Balance,
  Fees,
  Order,
  Settings,
  SpotBalances,
  SpotCollateralIds,
)
from tribulnation.margin_trade.market.exchanges import SpotExchange
from typed_margin_trade.info.spot_clearinghouse_state import (
  SpotClearinghouseStateEndpoint,
)

BTC: PerpUniverseItem = {
  'name': 'BTC',
  'szDecimals': 5,
  'maxLeverage': 20,
  'takerFee': Decimal('0.0001'),
  'makerFee': Decimal('0.0002'),
  'category': 'Crypto',
  'index': 0,
}
PRL: SpotToken = {
  'name': 'PRL',
  'szDecimals': 2,
  'weiDecimals': 8,
  'index': 1,
  'tokenId': '0x1',
  'isCanonical': True,
  'evmContract': None,
  'fullName': None,
}
USDC: SpotToken = {**PRL, 'name': 'USDC', 'szDecimals': 6, 'weiDecimals': 6, 'index': 0}
PAIR: SpotPair = {
  'name': 'PRL/USDC',
  'tokens': [1, 0],
  'index': 0,
  'isCanonical': True,
  'takerFee': Decimal('0.0015'),
  'makerFee': Decimal('-0.0005'),
  'spotMinBuyQuoteAmount': Decimal('10'),
  'spotMinSellBaseQuantity': Decimal('10'),
}

ADDRESS = '0x' + '1' * 40


def perp() -> PerpMarket:
  """A testnet BTC perpetual over a public client."""
  shared = MarginTradeMarket.new(mainnet=False).shared
  return PerpMarket(shared=shared, meta=BTC)


def spot() -> SpotMarket:
  """The testnet PRL/USDC pair over a public client."""
  shared = MarginTradeMarket.new(mainnet=False).shared
  return SpotMarket(shared=shared, meta=Pair(PAIR, PRL, USDC))


@pytest.mark.parametrize(
  'price',
  [Decimal('84512.37'), Decimal('76041.5'), Decimal('1.23456'), Decimal('0.1234567')],
)
def test_off_grid_price_raises(price: Decimal):
  """More than five significant figures, integers aside, or decimals than the tick:
  refused before signing rather than rounded."""
  order: Order = {'type': 'LIMIT', 'qty': Decimal('1'), 'price': price}
  with pytest.raises(ValueError, match='off the margin.trade grid'):
    perp().order_spec(order, {})


@pytest.mark.parametrize(
  ('market', 'price', 'wire'),
  [
    (perp, Decimal('84512'), Decimal('84512')),
    (perp, Decimal('123456'), Decimal('123456')),
    (perp, Decimal('4E+1'), Decimal('40')),
    (spot, Decimal('2.3714'), Decimal('2.3714')),
    (spot, Decimal('0.000123'), Decimal('0.000123')),
  ],
)
def test_on_grid_price_is_sent_positionally(
  market: Callable[[], PerpMarket | SpotMarket], price: Decimal, wire: Decimal
):
  """Valid prices, integers of any size included, go out unchanged and positional."""
  order: Order = {'type': 'LIMIT', 'qty': Decimal('1'), 'price': price}
  sent = market().order_spec(order, {})['p']
  assert sent == wire and 'E' not in str(sent)


def test_tick_size():
  """`10^-(max - szDecimals)`, the finest step; significant figures coarsen it."""
  assert tick_size(5, max_decimals=6) == Decimal('0.1')
  assert tick_size(2, max_decimals=8) == Decimal('0.000001')


def test_empty_book():
  """An empty book is `levels: []`, a one-sided one `[[...], []]`."""
  t = datetime(2026, 10, 21, tzinfo=timezone.utc)
  empty: L2Book = {'coin': 'PRL/USDC', 'time': t, 'levels': []}
  one_sided: L2Book = {
    'coin': 'PRL',
    'time': t,
    'levels': [[{'px': Decimal('2.35'), 'sz': Decimal('4'), 'n': 1}], []],
  }
  assert parse_book(empty).bids == [] and parse_book(empty).asks == []
  book = parse_book(one_sided)
  assert book.bids[0].price == Decimal('2.35') and book.asks == []


def test_order_state_is_signed():
  """Sells carry negative quantities; the filled part is `origSz - sz`."""
  state = order_state(
    {
      'coin': 'BTC',
      'side': 'A',
      'limitPx': Decimal('82655'),
      'sz': Decimal('0.0004'),
      'oid': 7,
      'timestamp': datetime(2026, 10, 21, tzinfo=timezone.utc),
      'origSz': Decimal('0.001'),
      'orderType': 'Limit',
      'reduceOnly': False,
      'isTrigger': False,
      'isPositionTpsl': False,
      'triggerCondition': 'N/A',
      'triggerPx': None,
    },
    active=True,
  )
  assert state.qty == Decimal('-0.001')
  assert state.filled_qty == Decimal('-0.0006')


def test_next_settlement():
  """Funding settles on the next full hour."""
  now = datetime(2026, 10, 21, 15, 26, 3, tzinfo=timezone.utc)
  assert next_settlement(now) == datetime(2026, 10, 21, 16, tzinfo=timezone.utc)


def test_cross_collateral():
  """The cross bucket with a 0.001 BTC position, as testnet reported it."""
  summary: MarginSummary = {
    'accountValue': Decimal('99998.090124'),
    'totalMarginUsed': Decimal('84.5638'),
    'totalNtlPos': Decimal('84.5638'),
    'totalRawUsd': Decimal('99998.090124'),
  }
  state: ClearinghouseState = {
    'assetPositions': [],
    'crossMarginSummary': summary,
    'marginSummary': summary,
    'crossMaintenanceMarginUsed': Decimal('2.114095'),
    'withdrawable': Decimal('99913.526324'),
    'time': datetime(2026, 10, 21, tzinfo=timezone.utc),
  }
  bucket = cross_collateral(state)
  assert bucket.free_collateral == Decimal('99913.526324')
  assert bucket.initial_margin == Decimal('84.5638')
  assert bucket.maintenance_margin == Decimal('2.114095')
  assert bucket.leverage == Decimal('84.5638') / Decimal('99998.090124')


@pytest.mark.parametrize(
  ('market', 'asset', 'price'),
  [(perp, 0, Decimal('76042')), (spot, 10000, Decimal('1.2346'))],
)
async def test_place_order_spec(
  market: Callable[[], PerpMarket | SpotMarket],
  asset: int,
  price: Decimal,
  monkeypatch: pytest.MonkeyPatch,
):
  """Asset index, side, price, size, tif and `cloid` go on the wire."""
  endpoint = AsyncMock(return_value={'statuses': [{'resting': {'oid': 5}}]})
  monkeypatch.setattr(OrderEndpoint, 'order', endpoint)
  m = market()
  order: Order = {
    'type': 'POST_ONLY',
    'qty': Decimal('-0.001'),
    'price': price,
    'client_order_id': '0x' + '1f' * 16,
  }
  response = await m.place_order(order)
  (specs,), kwargs = endpoint.call_args.args, endpoint.call_args.kwargs
  assert specs == [
    {
      'a': asset,
      'b': False,
      'p': price,
      's': Decimal('0.001'),
      'r': False,
      't': {'limit': {'tif': 'Alo'}},
      'c': '0x' + '1f' * 16,
    }
  ]
  assert kwargs == {'grouping': 'na'}
  assert response.id == '5' and response.filled_qty is None


@pytest.mark.parametrize('market', [perp, spot])
@pytest.mark.parametrize(
  ('settings', 'tif'),
  [
    ({}, 'Gtc'),
    ({'hyperliquid': {'limit_tif': 'Ioc'}}, 'Gtc'),
    ({'margin-trade': {'limit_tif': 'Ioc'}}, 'Ioc'),
    ({'margin-trade': {'limit_tif': 'Alo'}}, 'Alo'),
  ],
)
async def test_limit_tif_setting(
  market: Callable[[], PerpMarket | SpotMarket],
  settings: Settings,
  tif: str,
  monkeypatch: pytest.MonkeyPatch,
):
  """A LIMIT order is `Gtc` unless `settings['margin-trade']['limit_tif']` says
  otherwise; other venues' keys are ignored."""
  endpoint = AsyncMock(return_value={'statuses': [{'resting': {'oid': 5}}]})
  monkeypatch.setattr(OrderEndpoint, 'order', endpoint)
  order: Order = {'type': 'LIMIT', 'qty': Decimal('1'), 'price': Decimal('2')}
  await market().place_order(order, settings=settings)
  ((spec,),) = endpoint.call_args.args
  assert spec['t'] == {'limit': {'tif': tif}}


@pytest.mark.parametrize(('type', 'tif'), [('MARKET', 'Ioc'), ('POST_ONLY', 'Alo')])
async def test_limit_tif_leaves_other_types_alone(
  type: Any, tif: str, monkeypatch: pytest.MonkeyPatch
):
  """`limit_tif` applies to LIMIT orders only."""
  endpoint = AsyncMock(return_value={'statuses': [{'resting': {'oid': 5}}]})
  monkeypatch.setattr(OrderEndpoint, 'order', endpoint)
  order: Order = {'type': type, 'qty': Decimal('1'), 'price': Decimal('2')}
  await perp().place_order(order, settings={'margin-trade': {'limit_tif': 'Gtc'}})
  ((spec,),) = endpoint.call_args.args
  assert spec['t'] == {'limit': {'tif': tif}}


async def test_filled_order_reports_its_size(monkeypatch: pytest.MonkeyPatch):
  """A `filled` status reports `totalSz` as `filled_qty`."""
  filled: FilledOrder = {
    'oid': 9,
    'totalSz': Decimal('0.001'),
    'origSz': Decimal('0.001'),
    'avgPx': Decimal('84564.4'),
  }
  monkeypatch.setattr(
    OrderEndpoint, 'order', AsyncMock(return_value={'statuses': [{'filled': filled}]})
  )
  order: Order = {'type': 'MARKET', 'qty': Decimal('0.001'), 'price': Decimal('85418')}
  response = await perp().place_order(order)
  assert response.id == '9' and response.filled_qty == Decimal('0.001')


async def test_error_status_is_rejected(monkeypatch: pytest.MonkeyPatch):
  """An order's own error status (e.g. `slippage exceeded`) is a definitive refusal."""
  result = {'statuses': [{'error': 'slippage exceeded'}]}
  monkeypatch.setattr(OrderEndpoint, 'order', AsyncMock(return_value=result))
  order: Order = {'type': 'MARKET', 'qty': Decimal('0.001'), 'price': Decimal('101000')}
  with pytest.raises(OrderRejected):
    await perp().place_order(order)


async def test_cancel_of_a_gone_order_is_not_found(monkeypatch: pytest.MonkeyPatch):
  """`order not found` raises `OrderNotFound`."""
  monkeypatch.setattr(
    Cancel, 'cancel', AsyncMock(return_value={'statuses': ['order not found']})
  )
  with pytest.raises(OrderNotFound):
    await perp().cancel_order('1')


async def test_failed_cancel_raises(monkeypatch: pytest.MonkeyPatch):
  """Any other status but `success` is an ambiguous `ApiError`."""
  monkeypatch.setattr(
    Cancel, 'cancel', AsyncMock(return_value={'statuses': ['rate limited']})
  )
  with pytest.raises(ApiError) as raised:
    await perp().cancel_order('1')
  assert not isinstance(raised.value, OrderNotFound)


async def test_cancel_orders_reports_each_order(monkeypatch: pytest.MonkeyPatch):
  """One action, one outcome per order: `success` or its error."""
  statuses = ['success', 'order not found', 'busy']
  monkeypatch.setattr(Cancel, 'cancel', AsyncMock(return_value={'statuses': statuses}))
  results = await perp().cancel_orders(['1', '2', '3'])
  assert results[0] == 'success'
  assert isinstance(results[1], OrderNotFound)
  assert type(results[2]) is ApiError


async def test_replace_orders_is_one_batch_modify(monkeypatch: pytest.MonkeyPatch):
  """Every entry goes in one `batchModify`, as the old oid and the full new order."""
  filled: FilledOrder = {
    'oid': 8,
    'totalSz': Decimal('0.001'),
    'origSz': Decimal('0.002'),
    'avgPx': Decimal('76000'),
  }
  modify = AsyncMock(
    return_value={'statuses': [{'resting': {'oid': 7}}, {'filled': filled}]}
  )
  monkeypatch.setattr(BatchModify, 'batch_modify', modify)
  buy: Order = {'type': 'POST_ONLY', 'qty': Decimal('0.002'), 'price': Decimal('76000')}
  sell: Order = {'type': 'LIMIT', 'qty': Decimal('-0.002'), 'price': Decimal('76100')}

  results = await perp().replace_orders([('1', buy), ('2', sell)])

  (modifies,) = modify.call_args.args
  assert [(m['oid'], m['order']['b'], m['order']['s']) for m in modifies] == [
    (1, True, Decimal('0.002')),
    (2, False, Decimal('0.002')),
  ]
  assert [r.id for r in results if not isinstance(r, Exception)] == ['7', '8']


async def test_replace_of_a_gone_order_places_it(monkeypatch: pytest.MonkeyPatch):
  """The venue places nothing when the old order is gone, so the entry is placed afresh;
  any other entry error is ambiguous."""
  statuses = [
    {'error': 'cancel failed: order not found'},
    {'error': 'insufficient margin'},
  ]
  monkeypatch.setattr(
    BatchModify, 'batch_modify', AsyncMock(return_value={'statuses': statuses})
  )
  place = AsyncMock(return_value={'statuses': [{'resting': {'oid': 9}}]})
  monkeypatch.setattr(OrderEndpoint, 'order', place)
  order: Order = {'type': 'POST_ONLY', 'qty': Decimal('1'), 'price': Decimal('2')}

  gone, refused = await perp().replace_orders([('1', order), ('2', order)])

  assert place.await_count == 1
  assert not isinstance(gone, Exception) and gone.id == '9'
  assert type(refused) is ApiError


async def test_crossing_post_only_replace_is_rejected(monkeypatch: pytest.MonkeyPatch):
  """The venue cancelled the old order and refused the crossing post-only one."""
  statuses = [{'error': 'Canceled due to post only'}]
  monkeypatch.setattr(
    BatchModify, 'batch_modify', AsyncMock(return_value={'statuses': statuses})
  )
  place = AsyncMock()
  monkeypatch.setattr(OrderEndpoint, 'order', place)
  order: Order = {'type': 'POST_ONLY', 'qty': Decimal('1'), 'price': Decimal('2')}

  (result,) = await perp().replace_orders([('1', order)])

  assert isinstance(result, OrderRejected)
  place.assert_not_awaited()


async def test_replace_order_raises_its_error(monkeypatch: pytest.MonkeyPatch):
  """A single replace raises what its entry failed with, a failed request included."""
  monkeypatch.setattr(
    BatchModify, 'batch_modify', AsyncMock(side_effect=ApiError('timeout'))
  )
  order: Order = {'type': 'POST_ONLY', 'qty': Decimal('1'), 'price': Decimal('2')}
  with pytest.raises(ApiError, match='timeout'):
    await perp().replace_order('1', order)


async def test_rules_use_the_markets_own_fees(monkeypatch: pytest.MonkeyPatch):
  """Perpetual fees are the universe item's, charged in USD; spot names no fee asset."""
  m = perp()
  m.shared.perps['BTC'] = BTC
  rules = await m.rules()
  assert rules.fees is not None and rules.fees.taker_buy == Decimal('0.0001')
  assert rules.fees.maker_sell == Decimal('0.0002')
  assert rules.fee_asset == 'USD' and rules.tick_size == Decimal('0.1')
  s = spot()
  s.shared.pairs['PRL/USDC'] = Pair(PAIR, PRL, USDC)
  spot_rules = await s.rules()
  assert spot_rules.fee_asset is None
  assert spot_rules.fees is not None and spot_rules.fees.maker_buy == Decimal('-0.0005')
  assert (spot_rules.base, spot_rules.quote) == ('PRL', 'USDC')


@pytest.mark.parametrize(
  ('state', 'tradable'),
  [
    ({'tradingState': 'open'}, True),
    ({}, True),
    ({'tradingState': 'halted'}, False),
    ({'tradingState': 'halted', 'venueHalted': True}, False),
    ({'tradingState': 'open', 'venueHalted': True}, False),
  ],
)
async def test_halted_market_is_not_tradable(
  state: dict[str, Any], tradable: bool, monkeypatch: pytest.MonkeyPatch
):
  """`meta`'s `tradingState`/`venueHalted`, which typed-margin-trade drops, decide `api`."""
  raw = {'universe': [{**BTC, 'takerFee': '0.0001', 'makerFee': '0.0002', **state}]}
  meta = AsyncMock(return_value=raw)
  monkeypatch.setattr(Meta, 'meta', meta)
  rules = await perp().rules()
  meta.assert_awaited_once_with(validate=False)
  assert rules.api is tradable
  assert all(rules.details.get(k) == v for k, v in state.items())
  assert rules.fees is not None and rules.fees.taker_buy == Decimal('0.0001')


async def test_account_fees_are_the_markets_own_rates():
  """`fees()` returns `rules().fees`: the rates fills are charged."""
  m = perp()
  m.shared.perps['BTC'] = BTC
  assert await m.fees() == (await m.rules()).fees
  s = spot()
  s.shared.pairs['PRL/USDC'] = Pair(PAIR, PRL, USDC)
  assert await s.fees() == Fees(
    maker_buy=Decimal('-0.0005'),
    maker_sell=Decimal('-0.0005'),
    taker_buy=Decimal('0.0015'),
    taker_sell=Decimal('0.0015'),
  )


async def test_spot_and_perp_wallets_have_separate_collateral_ids(
  monkeypatch: pytest.MonkeyPatch,
):
  """Spot reserves on its tokens' spot IDs, perps on the separate perp wallet."""
  s = spot()
  s.shared.pairs['PRL/USDC'] = Pair(PAIR, PRL, USDC)
  assert await s.collateral_ids() == SpotCollateralIds(
    base='margin-trade-testnet:spot:PRL', quote='margin-trade-testnet:spot:USDC'
  )
  assert await perp().collateral_id() == 'margin-trade-testnet:perp'


async def test_spot_balances_net_holds(monkeypatch: pytest.MonkeyPatch):
  """Free is what resting orders do not hold; an unheld token is zero."""
  state: dict[str, Any] = {
    'balances': [
      {'coin': 'USDC', 'token': 0, 'total': Decimal(50), 'hold': Decimal(20)},
    ]
  }
  monkeypatch.setattr(
    SpotClearinghouseStateEndpoint,
    'spot_clearinghouse_state',
    AsyncMock(return_value=state),
  )
  shared = MarginTradeMarket.new(mainnet=False, address='0x' + '1' * 40).shared
  s = SpotMarket(shared=shared, meta=Pair(PAIR, PRL, USDC))
  assert await s.balances() == SpotBalances(
    base=Balance(total=Decimal(0), free=Decimal(0)),
    quote=Balance(total=Decimal(50), free=Decimal(30)),
  )
  exchange = SpotExchange(shared=s.shared)
  s.shared.pairs['PRL/USDC'] = Pair(PAIR, PRL, USDC)
  assert await exchange.balance('USDC') == Balance(total=Decimal(50), free=Decimal(30))
  with pytest.raises(ValueError, match='Unknown'):
    await exchange.balance('BTC')


async def test_unsupported_methods_raise():
  """Funding-rate history is not served by the venue."""
  with pytest.raises(NotImplementedError):
    perp().funding_rates()


def leverage_endpoints(
  monkeypatch: pytest.MonkeyPatch, mode: Literal['cross', 'isolated'] = 'cross'
) -> tuple[AsyncMock, AsyncMock]:
  """Stub `activeAssetData` (the account's `mode` at 3x) and `updateLeverage`."""
  data: ActiveAssetData = {
    'user': ADDRESS,
    'coin': 'BTC',
    'leverage': {'type': mode, 'value': 3},
    'maxTradeSzs': [Decimal(1), Decimal(1)],
    'availableToTrade': [Decimal(100), Decimal(100)],
  }
  read = AsyncMock(return_value=data)
  update = AsyncMock(return_value=None)
  monkeypatch.setattr(ActiveAssetDataEndpoint, 'active_asset_data', read)
  monkeypatch.setattr(UpdateLeverage, 'update_leverage', update)
  return read, update


def account_perp(meta: PerpUniverseItem = BTC) -> PerpMarket:
  """A testnet perpetual reading `ADDRESS`'s account."""
  shared = MarginTradeMarket.new(mainnet=False, address=ADDRESS).shared
  return PerpMarket(shared=shared, meta=meta)


@pytest.mark.parametrize('mode', ['cross', 'isolated'])
async def test_set_leverage_keeps_the_accounts_mode(
  mode: Literal['cross', 'isolated'], monkeypatch: pytest.MonkeyPatch
):
  """The whole value goes to the market's asset index in the mode read fresh."""
  read, update = leverage_endpoints(monkeypatch, mode)
  await account_perp({**BTC, 'index': 7}).set_leverage(Decimal('5.0'))
  read.assert_awaited_once_with(user=ADDRESS, coin='BTC')
  update.assert_awaited_once_with(asset=7, is_cross=mode == 'cross', leverage=5)


@pytest.mark.parametrize(
  'meta',
  [
    {**BTC, 'onlyIsolated': True},
    {**BTC, 'marginMode': 'noCross'},
  ],
)
async def test_set_leverage_on_an_isolated_only_market_stays_isolated(
  meta: PerpUniverseItem, monkeypatch: pytest.MonkeyPatch
):
  """A market refusing cross margin is set isolated whatever the account reports."""
  _, update = leverage_endpoints(monkeypatch, 'cross')
  await account_perp(meta).set_leverage(Decimal(5))
  update.assert_awaited_once_with(asset=0, is_cross=False, leverage=5)


async def test_set_leverage_on_a_strict_isolated_market_keeps_cross(
  monkeypatch: pytest.MonkeyPatch,
):
  """`strictIsolated` only locks an isolated position's margin, as on Hyperliquid:
  an account on cross stays cross."""
  _, update = leverage_endpoints(monkeypatch, 'cross')
  await account_perp({**BTC, 'marginMode': 'strictIsolated'}).set_leverage(Decimal(5))
  update.assert_awaited_once_with(asset=0, is_cross=True, leverage=5)


@pytest.mark.parametrize('leverage', [Decimal(0), Decimal(-2), Decimal('2.5')])
async def test_set_leverage_refuses_bad_values_before_any_request(
  leverage: Decimal, monkeypatch: pytest.MonkeyPatch
):
  """Only positive whole numbers are sent; nothing is read or written otherwise."""
  read, update = leverage_endpoints(monkeypatch)
  with pytest.raises(ValueError, match='positive whole'):
    await account_perp().set_leverage(leverage)
  read.assert_not_awaited()
  update.assert_not_awaited()


async def test_set_leverage_forgets_the_shared_read(monkeypatch: pytest.MonkeyPatch):
  """After setting, `leverage()` asks the venue again rather than reuse its answer."""
  read, _ = leverage_endpoints(monkeypatch)
  m = account_perp()
  hour = timedelta(hours=1)
  assert await m.leverage(ttl=hour) == Decimal(3)
  assert await m.leverage(ttl=hour) == Decimal(3)
  assert read.await_count == 1
  await m.set_leverage(Decimal(5))
  assert read.await_count == 2
  await m.leverage(ttl=hour)
  assert read.await_count == 3


async def test_failed_set_leverage_is_translated(monkeypatch: pytest.MonkeyPatch):
  """A venue refusal surfaces as the SDK's error, and the shared read is kept."""
  read, update = leverage_endpoints(monkeypatch)
  update.side_effect = typed_core.ApiError('leverage above maxLeverage')
  m = account_perp()
  await m.leverage(ttl=timedelta(hours=1))
  with pytest.raises(ApiError, match='maxLeverage'):
    await m.set_leverage(Decimal(50))
  await m.leverage(ttl=timedelta(hours=1))
  assert read.await_count == 2
