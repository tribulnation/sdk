"""Balances, positions, collateral, leverage and fees."""

from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_core import exceptions as typed
from typed_okx import OKX
from tribulnation.sdk.core import ApiError, Context, MissingData, NetworkError
from tribulnation.sdk.market import Fees, PerpMarket, SpotMarket
from tribulnation.okx import OkxMarket

from .trading_fakes import Answers, Trading


def currency(ccy: str, **fields: Any) -> dict[str, Any]:
  """A currency's row in futures mode, with a loss, an isolated position and a bot."""
  return {
    'ccy': ccy,
    'cashBal': Decimal(100),
    'availBal': Decimal(90),
    'availEq': Decimal(60),
    'eq': Decimal(95),
    'isoEq': Decimal(10),
    'stgyEq': Decimal(5),
    'imr': Decimal(20),
    'mmr': Decimal(4),
    'notionalLever': Decimal('1.5'),
    **fields,
  }


def position(id: str = 'BTC-USDT-SWAP', **fields: Any) -> dict[str, Any]:
  """A long position of 3 contracts in net mode."""
  return {
    'instId': id,
    'posSide': 'net',
    'pos': Decimal(3),
    'avgPx': Decimal(50000),
    'nonSettleAvgPx': '',
    'liqPx': Decimal(30000),
    'lever': Decimal(5),
    **fields,
  }


@pytest.fixture
def held(
  client: OKX, monkeypatch: pytest.MonkeyPatch, trading: Trading
) -> list[dict[str, Any]]:
  """The currencies of an account in futures mode, to fill in."""
  rows: list[dict[str, Any]] = []
  monkeypatch.setattr(client.account, 'balance', Answers([{'details': rows}]))
  return rows


@pytest.fixture
def positions(client: OKX, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
  """The account's positions, to fill in."""
  rows: list[dict[str, Any]] = []
  monkeypatch.setattr(client.account, 'positions', Answers(rows))
  return rows


async def test_balances(venue: OkxMarket, spot: SpotMarket, held: list[Any]):
  """The total is cash, without profit and loss. What is free is the smaller figure."""
  held += [currency('USDC'), currency('BTC', availEq='')]
  balances = await spot.balances()
  assert (balances.quote.total, balances.quote.free) == (100, 60)
  assert (balances.base.total, balances.base.free) == (100, 90)
  held[0].update(availEq=Decimal(95))
  exchange = await venue.spot_exchange('spot')
  assert (await exchange.balance('USDC')).free == 90
  held[0].update(availEq=Decimal(-1))
  assert (await exchange.balance('USDC')).free == 0
  nothing = await exchange.balance('ETH')
  assert (nothing.total, nothing.free) == (0, 0)


async def test_no_balance_row_is_an_error(
  client: OKX, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket
):
  """OKX documents one row; none is not an account without money."""
  monkeypatch.setattr(client.account, 'balance', Answers([]))
  with pytest.raises(ApiError, match='0 rows'):
    await spot.balances()


async def test_collateral(swap: PerpMarket, held: list[Any]):
  """The settlement currency's cross pool, without isolated positions and bots."""
  empty = await swap.perp_collateral()
  assert (empty.equity, empty.free_collateral, empty.initial_margin) == (0, 0, 0)
  held += [currency('USDC', eq=Decimal(7)), currency('USDT')]
  pool = await swap.perp_collateral()
  assert (pool.equity, pool.free_collateral) == (80, 60)
  assert (pool.initial_margin, pool.maintenance_margin) == (20, 4)
  assert (pool.leverage, pool.margin_mode) == (Decimal('1.5'), 'cross')
  assert await swap.collateral_id() == 'okx:spot:USDT'
  held[1].update(availEq=Decimal(-3))
  assert (await swap.perp_collateral()).free_collateral == 0
  for field in ('eq', 'isoEq', 'stgyEq', 'availEq'):
    held[1] = currency('USDT', **{field: ''})
    with pytest.raises(MissingData, match=field):
      await swap.perp_collateral()


async def test_collateral_without_a_position(swap: PerpMarket, held: list[Any]):
  """OKX leaves the margins and the leverage of a funded account empty."""
  held.append(currency('USDT', imr='', mmr='', notionalLever=''))
  pool = await swap.perp_collateral()
  assert (pool.equity, pool.free_collateral, pool.leverage) == (80, 60, 0)
  assert (pool.initial_margin, pool.maintenance_margin) == (0, 0)


async def test_available_notional(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket, held: list[Any]
):
  """Free collateral times the contract's leverage, before the first position too."""
  held.append(currency('USDT', imr='', mmr='', notionalLever=''))
  leverage = Answers([{'lever': Decimal(5)}])
  monkeypatch.setattr(client.account, 'leverage_info', leverage)
  assert await swap.available_notional() == 300


async def test_a_position(swap: PerpMarket, xperp: PerpMarket, positions: list[Any]):
  """In base units; the entry price before daily settlements when OKX has one."""
  assert (await swap.perp_position()).size == 0
  positions += [
    position(pos=Decimal(-3)),
    position('BTC-USD_UM_XPERP-310404', nonSettleAvgPx=Decimal(40000), liqPx=''),
  ]
  held = await swap.perp_position()
  assert (held.size, held.entry_price) == (Decimal('-0.03'), 50000)
  assert held.liquidation_price == 30000
  held = await xperp.perp_position()
  assert (held.size, held.entry_price) == (Decimal('0.0003'), 40000)
  assert held.liquidation_price is None
  positions[0].update(avgPx='')
  with pytest.raises(MissingData):
    await swap.perp_position()


async def test_a_position_without_optional_fields(
  xperp: PerpMarket, positions: list[Any]
):
  """OKX can leave out the fields that do not apply to an instrument type."""
  row = position('BTC-USD_UM_XPERP-310404')
  del row['nonSettleAvgPx'], row['liqPx']
  positions.append(row)
  held = await xperp.perp_position()
  assert held.entry_price == row['avgPx']
  assert held.liquidation_price is None


async def test_a_caller_can_retry_a_read(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket
):
  """Errors are the SDK's, and one that a retry can mend is retried when asked."""
  failures = [typed.NetworkError('dropped')] * 2

  def answer() -> list[Any]:
    """Fails twice, then has no position."""
    if failures:
      raise failures.pop()
    return []

  monkeypatch.setattr(client.account, 'positions', Answers(answer))
  with pytest.raises(NetworkError):
    await swap.perp_position()
  with Context().retried(max_retries=1, base_delay=0).use():
    assert (await swap.perp_position()).size == 0


async def test_several_positions_are_added_up(swap: PerpMarket, positions: list[Any]):
  """Long and short, cross and isolated. The entry is that of the side that is left."""
  long = position(posSide='long', pos=Decimal(3), avgPx=Decimal(100))
  more = position(posSide='long', pos=Decimal(1), avgPx=Decimal(200))
  short = position(posSide='short', pos=Decimal(2), avgPx=Decimal(900))
  positions += [long, short, more]
  held = await swap.perp_position()
  assert (held.size, held.entry_price) == (Decimal('0.02'), 125)
  assert held.liquidation_price is None
  positions[2:] = [position(posSide='short', pos=Decimal(1), avgPx=Decimal(900))]
  assert (await swap.perp_position()).size == 0


async def test_leverage(client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket):
  """One value for both sides, or an error."""
  rows = [{'lever': Decimal(5)}, {'lever': Decimal(5)}]
  monkeypatch.setattr(client.account, 'leverage_info', Answers(rows))
  assert await swap.leverage() == 5
  rows[1]['lever'] = Decimal(3)
  with pytest.raises(ApiError, match='3, 5'):
    await swap.leverage()
  rows.clear()
  with pytest.raises(MissingData):
    await swap.leverage()


async def test_setting_leverage(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket, trading: Trading
):
  """Whole, up to the contract's maximum, in cross margin. The shared value is read again,
  even when the answer was lost."""
  reads = Answers([{'lever': Decimal(5)}])
  sent = Answers([{}])
  monkeypatch.setattr(client.account, 'leverage_info', reads)
  monkeypatch.setattr(client.account, 'set_leverage', sent)
  for value in ('51', '0', '-1', '2.5'):
    with pytest.raises(ValueError):
      await swap.set_leverage(Decimal(value))
  assert sent.calls == []
  shared = timedelta(hours=1)
  await swap.leverage(ttl=shared)
  await swap.set_leverage(Decimal(50))
  [[order]] = [call['args'] for call in sent.calls]
  assert order == {'instId': 'BTC-USDT-SWAP', 'lever': 50, 'mgnMode': 'cross'}
  await swap.leverage(ttl=shared)
  assert len(reads.calls) == 2

  def lost(*_: Any) -> Any:
    """No answer."""
    raise typed.NetworkError('lost', sent=True)

  sent.rows = lost
  with pytest.raises(NetworkError):
    await swap.set_leverage(Decimal(3))
  await swap.leverage(ttl=shared)
  assert len(reads.calls) == 3


async def test_fees(
  client: OKX,
  monkeypatch: pytest.MonkeyPatch,
  spot: SpotMarket,
  swap: PerpMarket,
):
  """OKX's rates are negative when charged, and one group has a pair's or a family's."""
  group: dict[str, Any] = {'maker': Decimal('0.0001'), 'taker': Decimal('-0.0005')}
  answer = {'feeGroup': [group]}
  fees = Answers([answer])
  monkeypatch.setattr(client.account, 'trade_fee', fees)
  expected = Fees.symmetric(maker=Decimal('-0.0001'), taker=Decimal('0.0005'))
  assert await spot.fees() == expected
  assert await swap.fees() == expected
  assert await swap.fees() == expected
  assert fees.calls == [
    {'args': ('SPOT',), 'inst_id': 'BTC-USDC'},
    {'args': ('SWAP',), 'inst_family': 'BTC-USDT'},
  ]
  unusable: list[list[Any]] = [[], [group, group], [{**group, 'maker': ''}]]
  for groups in unusable:
    answer['feeGroup'] = groups
    with pytest.raises(MissingData):
      await swap.fees(refetch=True)
