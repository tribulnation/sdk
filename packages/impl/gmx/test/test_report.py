"""Snapshots of a wallet, from its address alone."""

from decimal import Decimal

import pytest
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.reporting import Position as HeldPosition

from .conftest import ETH, Venue
from .wallet import (
  OWNER,
  USD,
  USDC,
  WETH,
  PendingOrder,
  Position,
  Wallet,
  key_of,
)


async def test_a_snapshot(venue: Venue, wallet: Wallet):
  """What is in the wallet, in positions and in resting orders. A stop holds nothing."""
  wallet.usdc, wallet.weth = 34_000_000, 10**16
  wallet.positions = [Position(is_long=False, usd=80 * USD, tokens=5 * 10**16)]
  wallet.orders = [
    PendingOrder(key=key_of(1), type=3, pay=1_500_000),
    PendingOrder(key=key_of(2), type=8, pay=10**15, collateral_token=WETH),
    PendingOrder(key=key_of(3), type=6, pay=10**9),
  ]
  async with venue.report(OWNER) as report:
    (account,) = (await report.snapshot()).snapshot.subaccounts
  assert account.balances == {'USDC': Decimal('55.5'), 'WETH': Decimal('0.011')}
  assert account.positions == {
    ETH: HeldPosition(size=Decimal('-0.05'), avg_price=Decimal(1600))
  }


async def test_an_empty_wallet(venue: Venue, wallet: Wallet):
  """No zero balances."""
  wallet.usdc = 0
  async with venue.report(OWNER) as report:
    (account,) = (await report.snapshot()).snapshot.subaccounts
  assert (account.balances, account.positions) == ({}, {})


@pytest.mark.parametrize('type', [0, 2, 4])
async def test_a_pending_market_order_has_no_snapshot(
  venue: Venue, wallet: Wallet, type: int
):
  """Its USDC is in neither place."""
  wallet.orders = [PendingOrder(key=key_of(1), type=type)]
  async with venue.report(OWNER) as report:
    with pytest.raises(ApiError, match='pending'):
      await report.snapshot()


@pytest.mark.parametrize(
  'position',
  [
    Position(market=USDC, usd=USD, tokens=1),
    Position(collateral_token=WETH, usd=USD, tokens=1),
  ],
)
async def test_a_position_outside_the_exchange_is_not_left_out(
  venue: Venue, wallet: Wallet, position: Position
):
  """A snapshot without it would be wrong."""
  wallet.positions = [position]
  async with venue.report(OWNER) as report:
    with pytest.raises(NotImplementedError):
      await report.snapshot()


async def test_history_is_not_supported(venue: Venue):
  """The surface is being retired."""
  async with venue.report(OWNER) as report:
    with pytest.raises(NotImplementedError):
      async for _ in report.history():
        pass
