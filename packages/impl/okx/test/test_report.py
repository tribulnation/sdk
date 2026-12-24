"""Account snapshots."""

from dataclasses import dataclass, field, replace
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_okx import OKX
from tribulnation.sdk.core import ApiError, MissingData
from tribulnation.sdk.reporting import Position, SubaccountSnapshot
from tribulnation.okx import Report

SWAP = 'BTC-USDT-SWAP'
XPERP = 'BTC-USD_UM_XPERP-310404'


def held(id: str = SWAP, pos: str = '10', **fields: Any) -> dict[str, Any]:
  """A cross position in net mode, entered at 60000."""
  row: dict[str, Any] = {
    'instType': 'SWAP',
    'instId': id,
    'mgnMode': 'cross',
    'posSide': 'net',
    'pos': Decimal(pos),
    'avgPx': Decimal(60000),
  }
  return row | fields


@dataclass
class Account:
  """Fake of the account's endpoints: serves its rows, and records which were asked."""

  balance: list[Any] = field(default_factory=lambda: [{'details': []}])
  positions: list[Any] = field(default_factory=list[Any])
  funding: list[Any] = field(default_factory=list[Any])
  savings: list[Any] = field(default_factory=list[Any])
  on_chain: list[Any] = field(default_factory=list[Any])
  calls: list[str] = field(default_factory=list[str])


@pytest.fixture
def account(client: OKX, monkeypatch: pytest.MonkeyPatch) -> Account:
  """An account that holds nothing yet."""
  account = Account()

  def serve(resource: object, method: str, name: str):
    """Answer one endpoint with the rows of `name`."""

    async def answer() -> list[Any]:
      """The rows as they are now."""
      account.calls.append(name)
      return getattr(account, name)

    monkeypatch.setattr(resource, method, answer)

  serve(client.account, 'balance', 'balance')
  serve(client.account, 'positions', 'positions')
  serve(client.funding, 'balances', 'funding')
  serve(client.finance.simple_earn, 'balance', 'savings')
  serve(client.finance.on_chain_earn, 'orders_active', 'on_chain')
  return account


@pytest.fixture
def report(client: OKX, account: Account) -> Report:
  """A report of the fake account."""
  return Report(client=client)


async def snapshot(report: Report) -> dict[str | None, SubaccountSnapshot]:
  """The snapshot's accounts by name."""
  accounts = (await report.snapshot()).snapshot.subaccounts
  return {account.subaccount: account for account in accounts}


async def test_the_three_accounts(report: Report, account: Account):
  """Cash without unrealized profit, funds that are frozen, and both kinds of earn."""
  account.balance = [
    {
      'details': [
        {'ccy': 'USDT', 'cashBal': Decimal(1000), 'eq': Decimal(1250)},
        {'ccy': 'BTC', 'cashBal': Decimal(0), 'eq': Decimal(0)},
      ]
    }
  ]
  account.funding = [
    {
      'ccy': 'USDT',
      'bal': Decimal(30),
      'frozenBal': Decimal(10),
      'availBal': Decimal(20),
    }
  ]
  account.savings = [{'ccy': 'USDT', 'amt': Decimal(5), 'earnings': Decimal(1)}]
  account.on_chain = [
    {'investData': [{'ccy': 'USDT', 'amt': Decimal(2)}]},
    {
      'investData': [
        {'ccy': 'USDT', 'amt': Decimal(3)},
        {'ccy': 'DOT', 'amt': Decimal(4)},
      ]
    },
  ]
  record = await report.snapshot()
  assert record.snapshot.subaccounts == [
    SubaccountSnapshot(subaccount='trading', balances={'USDT': Decimal(1000)}),
    SubaccountSnapshot(subaccount='funding', balances={'USDT': Decimal(30)}),
    SubaccountSnapshot(
      subaccount='earn', balances={'USDT': Decimal(10), 'DOT': Decimal(4)}
    ),
  ]
  assert record.provenance == {
    'source': 'api',
    'service': 'okx',
    'id': record.snapshot.time.isoformat(),
  }


async def test_positions_are_in_base_units(
  report: Report, account: Account, instruments: Any
):
  """Contracts times their size, negative when short. A dated future counts too."""
  instruments.add(
    instType='FUTURES',
    instId='ETH-USDT-300329',
    ctType='linear',
    ctVal=Decimal('0.1'),
    ctMult=Decimal(1),
  )
  account.positions = [
    held(pos='-10'),
    held(XPERP, '10', instType='FUTURES'),
    held('ETH-USDT-300329', '10', instType='FUTURES'),
  ]
  assert (await snapshot(report))['trading'].positions == {
    SWAP: Position(size=Decimal('-0.1'), avg_price=Decimal(60000)),
    XPERP: Position(size=Decimal('0.001'), avg_price=Decimal(60000)),
    'ETH-USDT-300329': Position(size=Decimal(1), avg_price=Decimal(60000)),
  }


async def test_long_and_short_are_netted(report: Report, account: Account):
  """In long/short mode `posSide` has the direction, whatever sign `pos` has."""
  account.positions = [
    held(posSide='short', pos='20'),
    held(posSide='short', pos='-10'),
    held(posSide='long', pos='10'),
    held(XPERP, instType='FUTURES', posSide='long'),
    held(XPERP, instType='FUTURES', posSide='short'),
  ]
  assert (await snapshot(report))['trading'].positions == {
    SWAP: Position(size=Decimal('-0.2'), avg_price=Decimal(60000))
  }


async def test_closed_positions_are_left_out(
  report: Report, account: Account, instruments: Any
):
  """Whatever they are, they need nothing that OKX leaves empty."""
  account.positions = [held(pos='0', mgnMode='isolated', avgPx='')]
  assert (await snapshot(report))['trading'].positions == {}
  assert instruments.calls == []


@pytest.mark.parametrize(
  ('row', 'reason'),
  [
    (held(mgnMode='isolated'), 'isolated'),
    (held('BTC-USDT', instType='MARGIN', mgnMode='isolated'), 'isolated'),
    (held('BTC-USDT', instType='MARGIN'), 'BTC-USDT is not of a linear'),
    (held('BTC-USD-SWAP'), 'BTC-USD-SWAP is not of a linear'),
    (held('BTC-USD-300329-60000-C', instType='OPTION'), 'not of a linear'),
    (held('GONE-USDT-SWAP'), 'still lists'),
  ],
)
async def test_a_position_that_cannot_be_stated_raises(
  report: Report, account: Account, instruments: Any, row: dict[str, Any], reason: str
):
  """Left out, or with a wrong size, it would make wrong books."""
  instruments.add(
    instType='SWAP',
    instId='BTC-USD-SWAP',
    ctType='inverse',
    ctVal=Decimal(100),
    ctMult=Decimal(1),
  )
  account.positions = [held(), row]
  with pytest.raises(NotImplementedError, match=reason):
    await report.snapshot()


async def test_missing_figures_raise(report: Report, account: Account):
  """An empty string is never taken for zero, nor no row for an empty account."""
  account.positions = [held(avgPx='')]
  with pytest.raises(MissingData, match='avgPx') as caught:
    await report.snapshot()
  assert (caught.value.market_id, caught.value.field) == (SWAP, 'avgPx')
  account.positions = []
  account.savings = [{'ccy': 'USDT', 'amt': ''}]
  with pytest.raises(ApiError, match='USDT'):
    await report.snapshot()
  account.savings = []
  account.balance = []
  with pytest.raises(ApiError, match='0 rows'):
    await report.snapshot()


@pytest.mark.parametrize(
  ('changes', 'calls'),
  [
    (
      {'site': 'global'},
      {'balance', 'positions', 'funding', 'savings', 'on_chain'},
    ),
    ({'site': 'eea'}, {'balance', 'positions', 'funding', 'savings', 'on_chain'}),
    ({'site': 'us'}, {'balance', 'positions', 'funding'}),
    ({'site': 'eea', 'demo': True}, {'balance', 'positions', 'funding'}),
    ({'site': 'tr'}, {'balance', 'funding'}),
  ],
)
async def test_only_what_the_site_documents_is_read(
  report: Report, account: Account, changes: dict[str, Any], calls: set[str]
):
  """Each once, and never the account's mode: a snapshot is the same in all of them."""
  report = replace(report, **changes)
  record = await report.snapshot()
  assert sorted(account.calls) == sorted(calls)
  assert record.provenance == {
    'source': 'api',
    'service': 'okx_testnet' if report.demo else 'okx',
    'id': record.snapshot.time.isoformat(),
  }
  assert ('earn' in await snapshot(report)) == ('savings' in calls)


async def test_history_is_not_supported(report: Report):
  """It raises when it is read."""
  with pytest.raises(NotImplementedError):
    async for _ in report.history():
      pass
