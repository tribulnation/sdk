"""`Report.snapshot()` over the account edgeX's API documentation shows."""

import copy
from datetime import datetime, timezone
from decimal import Decimal as D

from typing_extensions import Any

import pytest

from tribulnation.edgex import Report
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.reporting import Position

from .conftest import KEYS, SAMPLES, FakeEdgex


@pytest.fixture
def asset(edgex: FakeEdgex) -> dict[str, Any]:
  """The account edgeX answers, to edit."""
  asset = copy.deepcopy(SAMPLES['asset'])
  asset['account']['contractIdToMarginMode'] = {}
  edgex.answers['getAccountAsset'] = lambda query: asset
  return asset


@pytest.fixture
async def report(edgex: FakeEdgex):
  """A report with an API key and no signer key."""
  async with Report.new(**KEYS) as report:
    yield report


async def test_snapshot(report: Report, asset: dict[str, Any]):
  """The balance is the equity less unrealized PnL, not `amount`; another coin's is left out."""
  asset['collateralList'].insert(
    0, {**asset['collateralList'][0], 'coinId': '2', 'legacyAmount': '1'}
  )
  record = await report.snapshot()
  [account] = record.snapshot.subaccounts
  assert account.subaccount == '100000000000000001'
  assert account.balances == {'USDC': D('15.501312')}
  assert account.positions == {
    'BTCUSDC': Position(size=D('0.001'), avg_price=D('97444.5'))
  }
  equity = D(asset['collateralAssetModelList'][0]['totalEquity'])
  unrealized = D(asset['positionAssetList'][0]['unrealizePnl'])
  assert equity - unrealized == D('15.501312')


async def test_a_short_and_zeros(report: Report, asset: dict[str, Any]):
  """A short is negative; a closed position and an empty balance are left out."""
  asset['positionList'][0]['openSize'] = '-0.001'
  asset['collateralList'][0]['legacyAmount'] = '0'
  [account] = (await report.snapshot()).snapshot.subaccounts
  assert account.positions['BTCUSDC'].size == D('-0.001')
  assert account.balances == {}
  asset['positionList'][0]['openSize'] = '0'
  asset['positionAssetList'] = []
  assert (await report.snapshot()).snapshot.subaccounts[0].positions == {}


@pytest.mark.parametrize(
  'missing', ['legacyAmount', 'balance', 'value', 'contract', 'margin modes']
)
async def test_a_partial_answer_is_refused(
  report: Report, asset: dict[str, Any], missing: str
):
  """Nothing is left out in silence or derived from other figures."""
  if missing == 'legacyAmount':
    del asset['collateralList'][0]['legacyAmount']
  elif missing == 'balance':
    asset['collateralList'] = []
  elif missing == 'value':
    asset['positionAssetList'] = []
  elif missing == 'margin modes':
    del asset['account']['contractIdToMarginMode']
  else:
    asset['positionList'][0]['contractId'] = '30000009'
  with pytest.raises(ApiError):
    await report.snapshot()


async def test_isolated_positions_are_not_supported(
  report: Report, asset: dict[str, Any]
):
  """edgeX does not say whether the balance includes their margin; a flat one is fine."""
  asset['account']['contractIdToMarginMode'] = {'30000001': '1'}
  with pytest.raises(NotImplementedError):
    await report.snapshot()
  asset['positionList'][0]['openSize'] = '0'
  assert (await report.snapshot()).snapshot.subaccounts[0].balances != {}


async def test_history_is_not_supported(report: Report):
  """The report is a snapshot only."""
  with pytest.raises(NotImplementedError):
    async for _ in report.history(datetime(2026, 1, 1, tzinfo=timezone.utc)):
      pass
