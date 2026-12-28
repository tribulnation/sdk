"""Account snapshots."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from typing_extensions import Any, cast

from typed_backpack import Backpack

from tribulnation.backpack import Report
from tribulnation.backpack.core import Shared


async def test_snapshot():
  """Every asset held, a debt included, and signed positions."""
  held = {
    'SOL': {'available': Decimal(1), 'locked': Decimal(1), 'staked': Decimal(0)},
    'BONK': {'available': Decimal(0), 'locked': Decimal(0), 'staked': Decimal(7)},
    'ETH': {'available': Decimal(0), 'locked': Decimal(0), 'staked': Decimal(0)},
  }
  loans: list[dict[str, Any]] = [
    {'symbol': 'USDC', 'netQuantity': Decimal(-5)},
    {'symbol': 'SOL', 'netQuantity': Decimal(1)},
  ]
  short: dict[str, Any] = {
    'symbol': 'BTC_USDC_PERP',
    'netQuantity': Decimal('-0.1'),
    'entryPrice': Decimal(49000),
  }
  client = SimpleNamespace(
    capital=SimpleNamespace(balances=AsyncMock(return_value=held)),
    borrow_lend=SimpleNamespace(positions=AsyncMock(return_value=loans)),
    position=SimpleNamespace(list=AsyncMock(return_value=[short])),
  )
  shared = Shared(client=cast(Backpack, client), account_id='main')
  [sub] = (await Report(shared=shared).snapshot()).snapshot.subaccounts
  assert sub.subaccount == 'main'
  assert sub.balances == {'USDC': -5, 'SOL': 3, 'BONK': 7}
  assert sub.positions['BTC_USDC_PERP'].size == Decimal('-0.1')
  assert sub.positions['BTC_USDC_PERP'].avg_price == 49000
