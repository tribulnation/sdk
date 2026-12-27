"""Account snapshots."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from typing_extensions import Any, cast

import pytest
from typed_pacifica import Pacifica

from tribulnation.pacifica import Report
from tribulnation.pacifica.core import Shared


def report(*, isolated: bool = False) -> Report:
  """A report over a fake account: USDC, SOL and a BTC short."""
  position: dict[str, Any] = {
    'symbol': 'BTC',
    'side': 'ask',
    'amount': Decimal('0.1'),
    'entry_price': Decimal(49000),
    'isolated': isolated,
  }
  spot: list[dict[str, Any]] = [
    {'symbol': 'SOL', 'amount': Decimal(3)},
    {'symbol': 'ETH', 'amount': Decimal(0)},
  ]
  info: dict[str, Any] = {
    'balance': Decimal(1000),
    'account_equity': Decimal(1200),
    'spot_balances': spot,
  }
  account = SimpleNamespace(
    info=AsyncMock(return_value=info),
    positions=AsyncMock(return_value={'data': [position]}),
  )
  client = cast(Pacifica, SimpleNamespace(account=account))
  return Report(shared=Shared(client=client, address='addr'))


async def test_snapshot():
  """USDC before unrealized PnL, the spot balances held, and signed positions."""
  record = await report().snapshot()
  [sub] = record.snapshot.subaccounts
  assert sub.subaccount == 'addr'
  assert sub.balances == {'USDC': 1000, 'SOL': 3}
  assert sub.positions['BTC'].size == Decimal('-0.1')
  assert sub.positions['BTC'].avg_price == 49000


async def test_isolated_positions_raise():
  """An isolated position's margin is not known to be in the balance."""
  with pytest.raises(NotImplementedError):
    await report(isolated=True).snapshot()


def test_a_report_needs_an_account():
  """Neither an address nor a key raises when it is built."""
  with pytest.raises(ValueError):
    Report.new()
