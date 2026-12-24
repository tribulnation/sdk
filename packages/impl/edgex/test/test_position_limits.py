"""Positions, the cross pool, leverage, position limits and fees, from the account read."""

import copy
from datetime import timedelta
from decimal import Decimal as D

from typing_extensions import Any

import pytest

from tribulnation.edgex.market.exchanges import EdgexPerpExchange
from tribulnation.sdk.core import MissingData, NetworkError
from tribulnation.sdk.market import Fees, PerpPosition, RemainingPositionLimit

from .conftest import SAMPLES, Dropped, FakeEdgex, contract

BTC, ETH = '30000001', '30000002'


@pytest.fixture
def asset(edgex: FakeEdgex) -> dict[str, Any]:
  """The account edgeX answers, to edit: long 0.001 BTC at 50x, cross."""
  asset = copy.deepcopy(SAMPLES['asset'])
  asset['account']['contractIdToMarginMode'] = {}
  edgex.answers['getAccountAsset'] = lambda query: asset
  edgex.answers['getTicker'] = lambda query: [
    {**SAMPLES['ticker'], 'markPrice': '46000'}
  ]
  return asset


def short(asset: dict[str, Any]):
  """Turn the position into a short that no price liquidates."""
  asset['positionList'][0].update(openSize='-0.001', openValue='-97.444500')
  asset['positionAssetList'][0].update(positionValue='-97.7', liquidatePrice='0')


async def test_positions(account: EdgexPerpExchange, asset: dict[str, Any]):
  """Signed as edgeX sends them, with no liquidation price written as 0."""
  assert await account.perp_position('BTCUSDC') == PerpPosition(
    size=D('0.001'), entry_price=D('97444.5'), liquidation_price=D('82354.9')
  )
  assert await account.perp_position('ETHUSDC') == PerpPosition()
  asset['positionList'].append(
    {**asset['positionList'][0], 'contractId': ETH, 'openSize': '2'}
  )
  asset['positionAssetList'].append(
    {
      **asset['positionAssetList'][0],
      'contractId': ETH,
      'avgEntryPrice': '3000',
      'liquidatePrice': '2000',
    }
  )
  assert await account.perp_position('ETHUSDC') == PerpPosition(
    size=D(2), entry_price=D(3000), liquidation_price=D(2000)
  )
  short(asset)
  assert await account.perp_position('BTCUSDC') == PerpPosition(
    size=D('-0.001'), entry_price=D('97444.5'), liquidation_price=None
  )
  assert await (await account.market('BTCUSDC')).delta() == D('-0.001')
  asset['positionList'][0]['openSize'] = '0'
  assert await account.perp_position('BTCUSDC') == PerpPosition()


async def test_a_position_without_its_value_is_missing_data(
  account: EdgexPerpExchange, asset: dict[str, Any]
):
  """Its entry price is not guessed."""
  asset['positionAssetList'] = []
  with pytest.raises(MissingData) as missing:
    await account.perp_position('BTCUSDC')
  assert missing.value.market_id == 'BTCUSDC'


async def test_collateral(account: EdgexPerpExchange, asset: dict[str, Any]):
  """One cross pool for every market and the exchange: the USDC row, wherever it is."""
  row = asset['collateralAssetModelList'][0]
  asset['collateralAssetModelList'].insert(
    0, {**row, 'coinId': '2', 'totalEquity': '1'}
  )
  pool = await account.perp_collateral('ETHUSDC')
  assert pool == await account.perp_collateral() == await account.collateral('BTCUSDC')
  assert pool.equity == D(row['totalEquity'])
  assert pool.free_collateral == D('13.836550')
  assert pool.initial_margin == D(row['initialMarginRequirement'])
  assert pool.maintenance_margin == D(row['riskValue'])
  assert pool.leverage == D(row['totalPositionValueAbs']) / pool.equity
  assert pool.margin_mode == 'cross'
  market = await account.market('BTCUSDC')
  assert await market.collateral_id() == 'main:perp'
  assert await market.available_notional() == D('13.836550') * 50
  row['totalEquity'] = '-1'
  assert (await account.perp_collateral()).leverage == 0


async def test_no_collateral_row_is_missing_data(
  account: EdgexPerpExchange, asset: dict[str, Any]
):
  """An empty list is not an empty account."""
  asset['collateralAssetModelList'] = []
  for market in (None, 'BTCUSDC'):
    with pytest.raises(MissingData):
      await account.perp_collateral(market)


@pytest.mark.parametrize(
  ('isolated', 'held', 'market', 'served'),
  [
    (BTC, True, 'BTCUSDC', False),
    (BTC, True, 'ETHUSDC', False),
    (BTC, True, None, False),
    (ETH, True, 'ETHUSDC', False),
    (ETH, True, 'BTCUSDC', True),
    (BTC, False, 'ETHUSDC', True),
  ],
)
async def test_isolated_margin_blocks_the_pool(
  account: EdgexPerpExchange,
  asset: dict[str, Any],
  isolated: str,
  held: bool,
  market: str | None,
  served: bool,
):
  """An open isolated position may or may not be in the totals; a flat one is not."""
  asset['account']['contractIdToMarginMode'] = {BTC: '0', ETH: '0', isolated: '1'}
  if not held:
    asset['positionList'][0]['openSize'] = '0'
  if served:
    assert (await account.perp_collateral(market)).margin_mode == 'cross'
  else:
    with pytest.raises(NotImplementedError):
      await account.perp_collateral(market)


@pytest.mark.parametrize('market', [None, 'BTCUSDC'])
async def test_unsent_margin_modes_are_missing_data(
  account: EdgexPerpExchange, asset: dict[str, Any], market: str | None
):
  """The position is not taken for a cross one."""
  del asset['account']['contractIdToMarginMode']
  with pytest.raises(MissingData) as missing:
    await account.perp_collateral(market)
  assert missing.value.field == 'contractIdToMarginMode'


async def test_leverage(account: EdgexPerpExchange, asset: dict[str, Any]):
  """The contract's setting, else the account's, else the contract's default, never above
  the first risk tier or the account's own limit."""
  assert await account.leverage('BTCUSDC') == 50
  assert await account.leverage('ETHUSDC') == 10
  default = asset['account']['defaultTradeSetting']
  default.update(isSetMaxLeverage=True, maxLeverage='20')
  assert await account.leverage('ETHUSDC') == 20
  default['maxLeverage'] = '500'
  assert await account.leverage('ETHUSDC') == 100
  asset['account']['maxLeverageLimit'] = '25'
  assert await account.leverage('BTCUSDC') == 25
  asset['account']['maxLeverageLimit'] = ''
  assert await account.leverage('BTCUSDC') == 50
  asset['account']['contractIdToTradeSetting'][BTC]['maxLeverage'] = ''
  with pytest.raises(MissingData):
    await account.leverage('BTCUSDC')


async def test_set_leverage(
  edgex: FakeEdgex, account: EdgexPerpExchange, asset: dict[str, Any]
):
  """The shared read is dropped, also when the answer is lost."""
  minute = timedelta(minutes=1)
  edgex.answers['updateLeverageSetting'] = lambda body: None
  await account.leverage('BTCUSDC', ttl=minute)
  await account.set_leverage('BTCUSDC', D('20'))
  assert edgex.asked('updateLeverageSetting') == [
    {'accountId': '42', 'contractId': BTC, 'leverage': '20'}
  ]
  await account.leverage('BTCUSDC', ttl=minute)
  assert len(edgex.asked('getAccountAsset')) == 2

  def drop(body: dict[str, Any]) -> Any:
    """Lose the answer."""
    raise Dropped

  edgex.answers['updateLeverageSetting'] = drop
  with pytest.raises(NetworkError):
    await account.set_leverage('BTCUSDC', D('30'))
  await account.leverage('BTCUSDC', ttl=minute)
  assert len(edgex.asked('getAccountAsset')) == 3


@pytest.mark.parametrize('leverage', ['0', '-1', '2.5', 'NaN', '101'])
async def test_impossible_leverages_are_refused_before_sending(
  edgex: FakeEdgex, account: EdgexPerpExchange, leverage: str
):
  """Only whole numbers up to the first tier's maximum."""
  with pytest.raises(ValueError):
    await account.set_leverage('BTCUSDC', D(leverage))
  assert edgex.asked('updateLeverageSetting') == []


async def test_remaining_position_limit(
  account: EdgexPerpExchange, asset: dict[str, Any]
):
  """The tier's bound at 50x, 3M, less what is held in that direction, whatever sign
  edgeX gives a short's value; a tier serves up to its own maximum leverage."""
  held = D(asset['positionAssetList'][0]['positionValue'])
  cap = D(3_000_000)
  limit = await account.remaining_position_limit('BTCUSDC', ttl=None)
  assert limit == RemainingPositionLimit(long=cap - held, short=cap)
  short(asset)
  for value in ('-97.7', '97.7'):
    asset['positionAssetList'][0]['positionValue'] = value
    limit = await account.remaining_position_limit('BTCUSDC', ttl=None)
    assert limit == RemainingPositionLimit(long=cap, short=cap - D('97.7'))
  own = asset['account']['contractIdToTradeSetting'][BTC]
  for leverage, cap in (('75', 3_000_000), ('80', 1_000_000), ('100', 1_000_000)):
    own['maxLeverage'] = leverage
    limit = await account.remaining_position_limit('BTCUSDC', ttl=None)
    assert limit.long == cap


async def test_the_maximum_position_bounds_the_limit(
  edgex: FakeEdgex, account: EdgexPerpExchange, asset: dict[str, Any]
):
  """300 BTC at the mark; without a mark there is no limit to report."""
  asset['positionList'] = []
  edgex.answers['getTicker'] = lambda query: [{**SAMPLES['ticker'], 'markPrice': '10'}]
  limit = await account.remaining_position_limit('BTCUSDC', ttl=None)
  assert limit == RemainingPositionLimit(long=D(3000), short=D(3000))
  with pytest.raises(MissingData):
    await account.remaining_position_limit('ETHUSDC', ttl=None)


async def test_account_reads_are_shared(
  edgex: FakeEdgex, account: EdgexPerpExchange, asset: dict[str, Any]
):
  """One request serves every method and market for `ttl`."""
  minute = timedelta(minutes=1)
  for market in ('BTCUSDC', 'ETHUSDC'):
    await account.perp_position(market, ttl=minute)
    await account.perp_collateral(market, ttl=minute)
    await account.available_notional(market, ttl=minute)
  await account.remaining_position_limit('BTCUSDC')
  assert len(edgex.asked('getAccountAsset')) == 1
  await account.perp_position('BTCUSDC')
  assert len(edgex.asked('getAccountAsset')) == 2


async def test_fees(
  edgex: FakeEdgex, account: EdgexPerpExchange, asset: dict[str, Any]
):
  """The contract's rates, else the account's, else the contract's standard ones; rates
  flagged as set but not sent are never replaced."""
  own = asset['account']['contractIdToTradeSetting'][BTC]
  default = asset['account']['defaultTradeSetting']
  assert await account.fees('BTCUSDC') == Fees.symmetric(
    maker=D('0.000180'), taker=D('0.000500')
  )
  own.update(isSetFeeRate=True, makerFeeRate='0', takerFeeRate='0.0003')
  assert await account.fees('BTCUSDC') == Fees.symmetric(maker=D(0), taker=D('0.0003'))
  own['isSetFeeDiscount'] = True
  with pytest.raises(NotImplementedError):
    await account.fees('BTCUSDC')
  own['isSetFeeDiscount'] = False
  own['takerFeeRate'] = ''
  with pytest.raises(MissingData):
    await account.fees('BTCUSDC')
  own['isSetFeeRate'] = default['isSetFeeRate'] = False
  for market in ('BTCUSDC', 'ETHUSDC'):
    assert await account.fees(market) == Fees.symmetric(
      maker=D('0.0004'), taker=D('0.00045')
    )
  rows = [contract(BTC, 'BTCUSDC', defaultTakerFeeRate='0.0005')]
  edgex.answers['getMetaData'] = lambda query: {
    **SAMPLES['metadata'],
    'contractList': rows,
  }
  assert (await account.fees('BTCUSDC', refetch=True)).taker_buy == D('0.0005')
  default['isSetFeeDiscount'] = True
  with pytest.raises(NotImplementedError):
    await account.fees('BTCUSDC')
