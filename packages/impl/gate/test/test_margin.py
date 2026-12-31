"""Margin snapshots: what an order can have, and the accounts that are refused."""

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any
from tribulnation.sdk.core import NotSupported
from tribulnation.sdk.market import PerpMarket, SpotMarket
from tribulnation.gate import GateMarket

from .fakes import Answers, Api

D = Decimal
TTL = timedelta(seconds=5)


@pytest.fixture
def wallet(api: Api) -> Answers:
  """The spot balances of a classic account."""
  api('account.unified.mode', Answers({'mode': 'classic'}))
  return api(
    'spot.accounts',
    Answers(
      [
        {'currency': 'BTC', 'available': D(2), 'locked': D(1)},
        {'currency': 'USDT', 'available': D(500), 'locked': D(100)},
      ]
    ),
  )


async def test_spot(spot: SpotMarket, wallet: Answers):
  """What orders lock buys and sells nothing."""
  margin = await spot.margin()
  assert margin.available_qty('buy', D(100), D(0)) == 5
  assert margin.available_qty('sell', D(100), D(9)) == 2
  assert margin.available_qty('sell', D(100), D(1)) == 1
  assert margin.hold(D(5), D(100), D(0)).amount == 500
  assert (margin.quote.equity, margin.base.equity) == (600, 3)
  assert margin.quote.collateral_id == 'gate:spot:USDT'


async def test_a_pair_paid_in_several_currencies(
  spot: SpotMarket, wallet: Answers, pair: dict[str, Any]
):
  """Its orders spend another currency than the quote. Its balances still read."""
  pair['trade_quotes'] = ['USDT', 'USD1']
  with pytest.raises(NotSupported, match='several currencies'):
    await spot.margin()
  assert wallet.calls == []
  assert (await spot.balances()).quote.free == 500


async def test_spot_of_a_unified_account(spot: SpotMarket, wallet: Answers, api: Api):
  """Its balances include loans."""
  api('account.unified.mode', Answers({'mode': 'single_currency'}))
  with pytest.raises(NotImplementedError, match='single_currency'):
    await spot.margin()


async def test_spot_requests(
  venue: GateMarket, pair: dict[str, Any], pairs: Answers, wallet: Answers
):
  """One for the markets of an account; afresh without a `ttl`."""
  pairs.rows = [pair, {**pair, 'id': 'ETH_USDT', 'base': 'ETH'}]
  markets = [await venue.spot_market(f'spot:{id}') for id in ('BTC_USDT', 'ETH_USDT')]
  await asyncio.gather(*(market.margin(ttl=TTL) for market in markets))
  assert len(wallet.calls) == 1
  await markets[0].margin()
  assert len(wallet.calls) == 2


async def test_perps_are_not_supported(perp: PerpMarket):
  """What Gate's account figures count was never checked on an account."""
  with pytest.raises(NotSupported):
    await perp.margin()
