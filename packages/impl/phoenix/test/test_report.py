"""Snapshots of every account of one wallet."""

from decimal import Decimal

import pytest
from tribulnation.phoenix import Report

from .fake import Row, Venue, subaccount


async def test_a_snapshot_has_every_account_that_holds_something():
  """Isolated positions too, and collateral that is not USDC."""
  cross = subaccount(
    collateral=-1_500_000,
    spotCollaterals=[
      {'symbol': 'cbBTC', 'balance': 25_000_000, 'decimals': 8},
      {'symbol': 'SOL', 'balance': 0, 'decimals': 9},
    ],
  )
  empty = subaccount(1, collateral=0, positions=[])
  record = await Venue(cross, empty, subaccount(2)).report().snapshot()
  first, second = record.snapshot.subaccounts
  assert (first.subaccount, second.subaccount) == ('wallet:0', 'wallet:2')
  assert first.balances == {'USDC': Decimal('-1.5'), 'cbBTC': Decimal('0.25')}
  assert first.positions['SOL'].size == 3
  assert second.positions['SOL'].avg_price == 90
  assert second.balances == {'USDC': 1000}


async def test_a_position_in_an_unlisted_market_raises():
  """Its size cannot be worked out, so it is never left out in silence."""
  position: Row = {'symbol': 'OLD', 'basePositionLots': 1, 'entryPriceUsd': Decimal(1)}
  with pytest.raises(ValueError, match='OLD'):
    await Venue(subaccount(positions=[position])).report().snapshot()


def test_a_report_needs_an_address():
  """A blank one is refused."""
  with pytest.raises(ValueError, match='address'):
    Report.new(address='')
