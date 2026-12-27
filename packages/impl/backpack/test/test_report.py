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
  held: list[dict[str, Any]] = [
    {'symbol': 'USDC', 'totalQuantity': Decimal(-5)},
    {'symbol': 'SOL', 'totalQuantity': Decimal(3)},
    {'symbol': 'ETH', 'totalQuantity': Decimal(0)},
  ]
  short: dict[str, Any] = {
    'symbol': 'BTC_USDC_PERP',
    'netQuantity': Decimal('-0.1'),
    'entryPrice': Decimal(49000),
  }
  client = SimpleNamespace(
    capital=SimpleNamespace(collateral=AsyncMock(return_value={'collateral': held})),
    position=SimpleNamespace(list=AsyncMock(return_value=[short])),
  )
  shared = Shared(client=cast(Backpack, client), account_id='main')
  [sub] = (await Report(shared=shared).snapshot()).snapshot.subaccounts
  assert sub.subaccount == 'main'
  assert sub.balances == {'USDC': -5, 'SOL': 3}
  assert sub.positions['BTC_USDC_PERP'].size == Decimal('-0.1')
  assert sub.positions['BTC_USDC_PERP'].avg_price == 49000
