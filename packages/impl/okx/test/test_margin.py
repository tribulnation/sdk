"""Margin snapshots: what they size, which accounts they refuse and what they ask."""

from datetime import timedelta
from decimal import Decimal
import asyncio

import pytest
from typing_extensions import Any
from typed_okx import OKX
from tribulnation.sdk.core import NotSupported
from tribulnation.sdk.market import PerpMarket, SpotMarket
from tribulnation.okx import OkxMarket

from .conftest import Instruments, instrument
from .test_position_limits import Limits, position
from .trading_fakes import Answers, Trading

ID = 'BTC-USDT-SWAP'
TTL = timedelta(minutes=1)
D = Decimal


def currency(ccy: str, **fields: Any) -> dict[str, Any]:
  """A currency's row: 100 of cash, 90 available and 60 after losses."""
  row: dict[str, Any] = {
    'ccy': ccy,
    'cashBal': D(100),
    'availBal': D(90),
    'availEq': D(60),
    'eq': D(100),
    'isoEq': D(0),
    'stgyEq': D(0),
    'imr': '',
    'mmr': '',
    'notionalLever': '',
    'liab': '',
    'colRes': '0',
    'rewardBal': D(0),
    'spotIsoBal': D(0),
    'smtSyncEq': D(0),
    'spotCopyTradingEq': '',
  }
  return {**row, **fields}


class Account:
  """A flat account in futures mode, at 10x: 6000 USDT free, and a mark of 50000."""

  def __init__(self, client: OKX, monkeypatch: pytest.MonkeyPatch, trading: Trading):
    self.config = trading.config
    self.limits = Limits(client, monkeypatch)
    self.limits.row.update(maxPlatOILmt='', maxPlatOICoinLmt='')
    self.usdt = currency('USDT', availEq=D(6000))
    self.held = [self.usdt, currency('USDC'), currency('BTC', availEq=D(2))]
    self.lever: dict[str, Any] = {'lever': D(10)}
    self.trading = trading
    self.reads = {
      **self.limits.reads,
      'balance': Answers([{'details': self.held}]),
      'leverage': Answers([self.lever]),
    }
    monkeypatch.setattr(client.account, 'balance', self.reads['balance'])
    monkeypatch.setattr(client.account, 'leverage_info', self.reads['leverage'])

  def requests(self) -> dict[str, int]:
    """How often each read was sent, leaving out those never sent."""
    sent = {name: len(read.calls) for name, read in self.reads.items() if read.calls}
    return {**sent, 'config': self.trading.config_reads}


@pytest.fixture
def account(client: OKX, monkeypatch: pytest.MonkeyPatch, trading: Trading) -> Account:
  """The account, to change."""
  return Account(client, monkeypatch, trading)


async def test_spot(spot: SpotMarket, account: Account):
  """A buy spends the smaller free quote; a sell the free base, up to the position."""
  for config in ({'acctLv': '2'}, {'acctLv': '1'}):
    account.config.update(config)
    margin = await spot.margin()
    assert margin.available_qty('buy', D(50), D(0)) == D('1.2')
    assert margin.available_qty('sell', D(50), D(5)) == 2
    assert margin.available_qty('sell', D(50), D(1)) == 1
    assert (margin.quote.equity, margin.quote.collateral_id) == (100, 'okx:spot:USDC')


async def test_spot_requests(
  venue: OkxMarket, instruments: Instruments, account: Account
):
  """One balance for all pairs of an account under a `ttl`, and one each without."""
  [pair] = [row for row in instruments.rows if row['instType'] == 'SPOT']
  instruments.rows.append(
    instrument(**{**pair, 'instId': 'ETH-USDC', 'baseCcy': 'ETH'})
  )
  pairs = [await venue.spot_market(f'spot:{id}') for id in ('BTC-USDC', 'ETH-USDC')]
  for market in pairs:
    await market.margin(ttl=TTL)
  assert account.requests() == {'balance': 1, 'config': 1}
  await pairs[0].margin()
  assert account.requests() == {'balance': 2, 'config': 1}


@pytest.mark.parametrize('mode', ['3', '4'])
async def test_spot_refuses_modes_with_loans(
  spot: SpotMarket, account: Account, mode: str
):
  """The balance is not what orders can spend there."""
  account.config.update(acctLv=mode)
  with pytest.raises(NotSupported, match=f'account mode {mode}'):
    await spot.margin()


async def test_spot_refuses_borrowing_and_debts(spot: SpotMarket, account: Account):
  """Also a debt in a currency of another pair, but not one of zero."""
  account.held[0].update(liab=D(0))
  await spot.margin()
  account.held[0].update(liab=D(1))
  with pytest.raises(NotSupported, match='owes'):
    await spot.margin()
  account.held[0].update(liab='')
  account.config.update(acctLv='1', enableSpotBorrow=True)
  with pytest.raises(NotSupported, match='enableSpotBorrow'):
    await spot.margin()


async def test_spot_needs_what_positions_leave(spot: SpotMarket, account: Account):
  """Empty in futures mode is unknown; in spot mode there are no positions."""
  for row in account.held[1:]:
    row.update(availEq='')
    with pytest.raises(NotSupported, match=row['ccy']):
      await spot.margin()
    assert (await spot.balances()).base.total == 100
    row.update(availEq=D(1))
  account.held[1].update(availEq='')
  account.config.update(acctLv='1')
  assert (await spot.margin()).quote.free_collateral == 90


@pytest.mark.parametrize('held', [1, 2])
async def test_spot_refuses_a_trading_bonus(
  spot: SpotMarket, swap: PerpMarket, account: Account, held: int
):
  """In either currency of the pair: only the margin of swaps can use it."""
  account.usdt.update(rewardBal=D(1))
  await spot.margin()
  await swap.margin()
  account.held[held].update(rewardBal=D(1))
  with pytest.raises(NotSupported, match='trading bonus'):
    await spot.margin()


@pytest.mark.parametrize('field', ['spotIsoBal', 'smtSyncEq', 'spotCopyTradingEq'])
async def test_refuses_what_copy_trading_holds(
  spot: SpotMarket, swap: PerpMarket, account: Account, field: str
):
  """In a currency of the market; one elsewhere changes nothing."""
  usdt, usdc, btc = account.held
  usdt.update({field: D(1)})
  await spot.margin()
  with pytest.raises(NotSupported, match='USDT copy trading'):
    await swap.margin()
  usdt.update({field: D(0)})
  for row in (usdc, btc):
    row.update({field: D(1)})
    await swap.margin()
    with pytest.raises(NotSupported, match=f'{row["ccy"]} copy trading'):
      await spot.margin()
    row.update({field: D(0)})


async def test_a_flat_swap(swap: PerpMarket, account: Account):
  """Opening costs the higher of price and mark over the leverage, and what it loses."""
  account.limits.tiers[0].update(maxSz=D(1000))
  margin = await swap.margin()
  assert margin.available_qty('buy', D(50000), D(0)) == D('1.2')
  assert margin.available_qty('sell', D(50000), D(0)) == D('1.2')
  assert margin.available_qty('sell', D(60000), D(0)) == 1
  assert margin.available_qty('buy', D(40000), D(0)) == D('1.2')
  assert margin.available_qty('buy', D(55000), D(0)) == D(6000) / (5500 + 5000)
  assert margin.funding.collateral_id == 'okx:spot:USDT'
  assert (margin.leverage, margin.mark, margin.counted_position) == (10, 50000, 0)


async def test_a_swap_with_a_position(swap: PerpMarket, account: Account):
  """Long 0.5: closing is free, and turning around adds what the pool opens."""
  account.usdt.update(availEq=D(1000), mmr=D(5))
  account.limits.positions.append(
    {**position(ID, 50, 10), 'avgPx': D(50000), 'nonSettleAvgPx': ''}
  )
  margin = await swap.margin()
  assert margin.counted_position == D('0.5')
  assert margin.available_qty('buy', D(50000), D('0.5')) == D('0.2')
  assert margin.available_qty('sell', D(50000), D('0.5')) == D('0.7')
  assert margin.hold(D('-0.5'), D(50000), D('0.5')).amount == 0
  assert margin.available_qty('sell', D(49000), D('0.5')) == D('0.5') + D(500) / 6000
  assert margin.maintenance_ratio == D('0.05')


async def test_a_reduce_only_order_keeps_a_swap_from_turning(
  swap: PerpMarket, account: Account
):
  """OKX refuses to turn around beside one on the same side and market."""
  account.limits.positions.append(
    {**position(ID, 50, 10), 'avgPx': D(50000), 'nonSettleAvgPx': ''}
  )
  order: dict[str, Any] = {
    'instId': ID,
    'side': 'sell',
    'sz': D(20),
    'accFillSz': D(0),
    'ordId': '1',
    'reduceOnly': True,
  }
  account.limits.orders.append(order)
  held, price = D('0.3'), D(50000)
  margin = await swap.margin()
  assert margin.available_qty('sell', price, held) == held
  assert margin.available_qty('buy', price, held) > 0
  for change in ({'reduceOnly': False}, {'instId': 'ETH-USDT-SWAP'}):
    order.update(reduceOnly=True)
    order.update(change)
    assert (await swap.margin()).available_qty('sell', price, held) > held
  order.update(instId=ID, side='buy', reduceOnly=True)
  margin = await swap.margin()
  assert margin.available_qty('buy', price, D('-0.3')) == D('0.3')


async def test_limits_bound_a_swap(swap: PerpMarket, account: Account):
  """OKX's own remainder, in value at the mark."""
  account.limits.row.update(longPosRemainingQuota=D(5000), shortPosRemainingQuota=D(0))
  margin = await swap.margin()
  assert margin.available_qty('buy', D(50000), D(0)) == D('0.1')
  assert margin.available_qty('buy', D(25000), D(0)) == D('0.1')
  assert margin.available_qty('sell', D(50000), D(0)) == 0


async def test_swap_requests(
  venue: OkxMarket, instruments: Instruments, account: Account
):
  """Six for a snapshot. More swaps under a `ttl` add their leverage and their tiers."""
  other = 'ETH-USDT-SWAP'
  [row] = [row for row in instruments.rows if row['instId'] == ID]
  instruments.rows.append(instrument(**{**row, 'instId': other, 'instFamily': 'ETH'}))
  account.limits.reads['instruments'].rows = [
    account.limits.row,
    {**account.limits.row, 'instId': other, 'instFamily': 'ETH'},
  ]
  account.limits.marks.append({'instId': other, 'markPx': D(1000)})
  first, second = [await venue.perp_market(f'perp:{id}') for id in (ID, other)]
  once = dict.fromkeys(
    ('instruments', 'positions', 'orders', 'marks', 'balance', 'leverage'), 1
  )
  await first.margin()
  assert account.requests() == {**once, 'tiers': 1, 'config': 1}
  await first.margin()
  twice = dict.fromkeys(once, 2)
  assert account.requests() == {**twice, 'tiers': 1, 'config': 1}
  third = dict.fromkeys(once, 3)
  await first.margin(ttl=timedelta(0))
  assert account.requests() == {**third, 'tiers': 1, 'config': 1}
  await asyncio.gather(first.margin(ttl=TTL), second.margin(ttl=TTL))
  assert account.requests() == {**third, 'leverage': 4, 'tiers': 2, 'config': 1}


async def test_a_swap_refuses_other_modes(swap: PerpMarket, account: Account):
  """Only one pool per currency, with one net position."""
  for mode in ('1', '3', '4'):
    account.config.update(acctLv=mode)
    account.trading.config_reads = 0
    swap.cache.reads.forget('config')  # type: ignore[attr-defined]
    with pytest.raises(NotSupported, match=f'account mode {mode}'):
      await swap.margin()
  account.config.update(acctLv='2', posMode='long_short_mode')
  swap.cache.reads.forget('config')  # type: ignore[attr-defined]
  with pytest.raises(NotSupported, match='long_short_mode'):
    await swap.margin()


async def test_a_swap_refuses_its_isolated_position(swap: PerpMarket, account: Account):
  """An order would open a cross one beside it. One of another market changes nothing."""
  row: dict[str, Any] = {
    **position(ID, 5, 10),
    'avgPx': D(50000),
    'mgnMode': 'isolated',
  }
  account.limits.positions.append(row)
  with pytest.raises(NotSupported, match='isolated'):
    await swap.margin()
  row.update(pos=D(0))
  await swap.margin()
  row.update(pos=D(5), instId='ETH-USDT-SWAP')
  await swap.margin()


@pytest.mark.parametrize('field', ['maxPlatOILmt', 'maxPlatOICoinLmt'])
async def test_a_swap_refuses_a_cap_on_the_market(
  swap: PerpMarket, account: Account, field: str
):
  """OKX refuses opening orders once everyone's positions reach it."""
  account.limits.row.update({field: D(10**9)})
  with pytest.raises(NotSupported, match='open interest'):
    await swap.margin()
  assert (await swap.remaining_position_limit()).long == 50_000


async def test_a_swap_refuses_missing_limits(swap: PerpMarket, account: Account):
  """Each is a bound that OKX applies, so what is left of it must be known."""
  row = account.limits.row
  for field in ('longPosRemainingQuota', 'shortPosRemainingQuota', 'lever'):
    kept = row[field]
    row[field] = ''
    with pytest.raises(NotSupported, match='every position limit'):
      await swap.margin()
    row[field] = kept
  account.limits.tiers.clear()
  with pytest.raises(NotSupported, match='every position limit'):
    await swap.margin()


async def test_a_swap_refuses_a_leverage_above_its_maximum(
  swap: PerpMarket, account: Account
):
  """It would make an order look cheaper than OKX's."""
  account.lever.update(lever=D(100))
  await swap.margin()
  account.lever.update(lever=D(101))
  with pytest.raises(NotSupported, match='above its maximum'):
    await swap.margin()


async def test_a_swap_refuses_a_restricted_collateral(
  swap: PerpMarket, account: Account
):
  """At the platform's limit, OKX takes no more of a currency as margin."""
  account.usdt.update(colRes='1')
  await swap.margin()
  account.usdt.update(colRes='2')
  with pytest.raises(NotSupported, match='takes no more USDT'):
    await swap.margin()


async def test_a_swap_margined_in_another_currency(
  venue: OkxMarket, instruments: Instruments, account: Account
):
  """The pool must be in the unit of the prices."""
  [row] = [row for row in instruments.rows if row['instId'] == ID]
  row['settleCcy'] = 'USDC'
  swap = await venue.perp_market(f'perp:{ID}')
  with pytest.raises(NotSupported, match='priced in USDT and margined in USDC'):
    await swap.margin()


async def test_no_xperp(xperp: PerpMarket, account: Account):
  """OKX does not say which balances margin it."""
  with pytest.raises(NotSupported, match='X-Perps'):
    await xperp.margin()
