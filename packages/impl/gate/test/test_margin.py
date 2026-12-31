"""Margin snapshots: what an order can have, and the accounts that are refused."""

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any
from tribulnation.sdk.core import MissingData, NotSupported
from tribulnation.sdk.market import MarginMarket, PerpMarket, SpotMarket
from tribulnation.gate import GateMarket

from .fakes import FUTURES, POSITION, Answers, Api, Paged, without

D = Decimal
TTL = timedelta(seconds=5)
POOL: dict[str, Any] = {
  **FUTURES,
  'available': D('101.5'),
  'bonus': D(0),
  'cross_unrealised_pnl': D(0),
}
"""An account with 101.5 USDT free, its lowest figure: 100 at 20x, after what the
liquidation fee takes."""
FLAT: dict[str, Any] = {**POSITION, 'size': D(0)}
TIERS: list[dict[str, Any]] = [{'risk_limit': D(5000), 'leverage_max': D(50)}]


def order(size: int, *, price: int = 101, left: int | None = None) -> dict[str, Any]:
  """An open order on the contract, of `size` contracts."""
  return {
    'id': size,
    'contract': 'BTC_USDT',
    'size': D(size),
    'left': D(size if left is None else left),
    'price': D(price),
  }


@pytest.fixture
def pool(api: Api) -> Answers:
  """The futures account."""
  return api('futures.accounts', Answers(POOL))


@pytest.fixture
def orders(api: Api) -> Paged:
  """The account's open orders: none."""
  return api('futures.orders_paged', Paged([[]]))


@pytest.fixture
def tiers(api: Api) -> Answers:
  """The contract's risk limits."""
  return api('futures.risk_limit_tiers', Answers(TIERS))


@pytest.fixture
def account(
  pool: Answers,
  positions: Answers,
  orders: Paged,
  tiers: Answers,
  contract: dict[str, Any],
):
  """A short of 0.05 at 20x, and everything a snapshot reads."""
  contract['enable_bonus'] = True
  positions.rows = [{**POSITION, 'unrealised_pnl': D(0)}]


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


@pytest.mark.usefixtures('account')
async def test_perp(perp: PerpMarket):
  """Growing the short takes the free margin; a buy only closes it."""
  margin = await perp.margin()
  held = D('-0.05')
  assert margin.position == held and margin.leverage == 20 and margin.mark == 101
  assert margin.funding.free_collateral == 100
  assert margin.funding.collateral_id == 'gate:perp'
  sold = margin.available_qty('sell', D(101), held)
  assert sold == pytest.approx(D(2000) / 101)
  assert margin.hold(-sold, D(101), held).amount == pytest.approx(D(100))
  assert margin.available_qty('sell', D(202), held) == pytest.approx(D(2000) / 202)
  assert margin.available_qty('sell', D(100), held) == pytest.approx(D(2000) / 121)
  assert margin.available_qty('buy', D(101), held) == D('0.05')
  assert margin.available_qty('buy', D(101), D(-1)) == 1
  assert margin.hold(D('0.05'), D(101), held).amount == 0


@pytest.mark.usefixtures('account')
async def test_a_long_is_only_closed(perp: PerpMarket, positions: Answers):
  """The same with the sides swapped."""
  positions.rows = [{**POSITION, 'size': D(5)}]
  margin = await perp.margin()
  assert margin.available_qty('sell', D(101), D('0.05')) == D('0.05')
  assert margin.available_qty('buy', D(101), D('0.05')) == pytest.approx(D(2000) / 101)


@pytest.mark.usefixtures('account')
async def test_flat(perp: PerpMarket, positions: Answers):
  """Either side opens."""
  positions.rows = [FLAT]
  margin = await perp.margin()
  assert margin.available_qty('sell', D(101), D(0)) == pytest.approx(D(2000) / 101)
  assert margin.available_qty('buy', D(101), D(0)) == pytest.approx(D(2000) / 101)


@pytest.mark.usefixtures('account')
@pytest.mark.parametrize(
  'figures, free',
  [
    ({'cross_available': D('20.3')}, 20),
    ({'cross_margin_balance': D('320.3')}, 20),
    ({'cross_initial_margin': D('879.7')}, 20),
    ({'cross_order_margin': D('779.7')}, 20),
    ({'cross_unrealised_pnl': D('679.7')}, 20),
    ({'cross_unrealised_pnl': D('-679.7')}, 20),
    ({'cross_available': D(-1)}, 0),
  ],
)
async def test_the_lowest_figure_is_free(
  perp: PerpMarket, pool: Answers, figures: Any, free: int
):
  """Gate does not say what each one counts."""
  pool.rows = {**POOL, **figures}
  assert (await perp.margin()).funding.free_collateral == free


@pytest.mark.usefixtures('account')
@pytest.mark.parametrize('sign', [1, -1])
async def test_a_profit_does_not_make_up_for_a_loss(
  perp: PerpMarket, positions: Answers, sign: int
):
  """The account has their sum only. Isolated and flat positions are not in its pool."""
  other: dict[str, Any] = {
    **POSITION,
    'contract': 'ETH_USDT',
    'unrealised_pnl': D('679.7') * sign,
  }
  positions.rows = [
    {**POSITION, 'unrealised_pnl': D('-679.7') * sign / 2},
    other,
    {**other, 'contract': 'SOL_USDT', 'pos_margin_mode': 'isolated'},
    {**other, 'contract': 'XRP_USDT', 'size': D(0)},
  ]
  assert (await perp.margin()).funding.free_collateral == 20
  positions.rows = [without(POSITION, 'unrealised_pnl')]
  with pytest.raises(MissingData, match='unrealised_pnl'):
    await perp.margin()


@pytest.mark.usefixtures('account')
@pytest.mark.parametrize(
  'field',
  [
    'available',
    'bonus',
    'cross_available',
    'cross_margin_balance',
    'cross_unrealised_pnl',
    'cross_initial_margin',
    'cross_order_margin',
  ],
)
async def test_a_figure_missing(perp: PerpMarket, pool: Answers, field: str):
  """It is not taken for zero."""
  pool.rows = without(POOL, field)
  with pytest.raises(MissingData) as caught:
    await perp.margin()
  assert caught.value.field == field


@pytest.mark.usefixtures('account')
async def test_the_risk_limit(perp: PerpMarket, tiers: Answers, orders: Paged):
  """Orders of the same side use it, at their price when it is above the mark."""
  tiers.rows = [{'risk_limit': D(1010), 'leverage_max': D(50)}]
  held = D('-0.05')
  margin = await perp.margin()
  assert margin.available_qty('sell', D(101), held) == D('9.95')
  orders.pages = [[order(-100), {**order(-100, price=202), 'id': 1}]]
  margin = await perp.margin()
  # 1010 less 0.05 and 2 at the mark, and 1 more at the mark for the price of the second.
  assert margin.available_qty('sell', D(101), held) == D('6.95')


@pytest.mark.usefixtures('account')
@pytest.mark.parametrize('size', [0, -5])
async def test_an_isolated_contract(perp: PerpMarket, positions: Answers, size: int):
  """Refused, flat or not."""
  positions.rows = [{**POSITION, 'size': D(size), 'pos_margin_mode': 'isolated'}]
  with pytest.raises(NotSupported, match='isolated'):
    await perp.margin()


@pytest.mark.usefixtures('account')
async def test_trial_funds(perp: PerpMarket, pool: Answers, contract: dict[str, Any]):
  """Refused where the contract does not take them."""
  pool.rows = {**POOL, 'bonus': D(10)}
  assert (await perp.margin()).funding.free_collateral == 100
  contract['enable_bonus'] = False
  with pytest.raises(NotSupported, match='trial funds'):
    await perp.margin()
  pool.rows = POOL
  assert (await perp.margin()).funding.free_collateral == 100


@pytest.mark.usefixtures('account')
@pytest.mark.parametrize('sign', [1, -1])
async def test_closing_orders_larger_than_the_position(
  perp: PerpMarket, positions: Answers, orders: Paged, sign: int
):
  """They hold margin too. Those that only close it, or are of its side, do not matter."""
  positions.rows = [{**POSITION, 'size': D(-5 * sign)}]
  orders.pages = [
    [order(3 * sign), order(9 * sign, left=2), order(-99 * sign)],
    [{**order(9 * sign), 'id': 1, 'contract': 'ETH_USDT'}],
  ]
  assert (await perp.margin()).position == D('-0.05') * sign
  orders.pages = [[order(3 * sign), order(9 * sign, left=3)]]
  with pytest.raises(NotSupported, match='larger than it'):
    await perp.margin()


@pytest.mark.usefixtures('account')
@pytest.mark.parametrize(
  'modes', [{'margin_mode': 1}, {'enable_credit': True}, {'position_mode': 'dual'}]
)
async def test_other_account_modes(perp: PerpMarket, pool: Answers, modes: Any):
  """A unified or hedged account is refused."""
  pool.rows = {**POOL, **modes}
  with pytest.raises(NotImplementedError, match='not supported in'):
    await perp.margin()


@pytest.mark.usefixtures('account')
async def test_perp_requests(
  venue: GateMarket,
  contract: dict[str, Any],
  contracts: Answers,
  pool: Answers,
  positions: Answers,
  orders: Paged,
  tiers: Answers,
):
  """Four for the markets of an account, and one an hour per contract for its risk limits;
  afresh without a `ttl`."""
  contracts.rows = [contract, {**contract, 'name': 'ETH_USDT'}]
  positions.rows = [POSITION, {**POSITION, 'contract': 'ETH_USDT'}]
  ids = ('BTC_USDT', 'ETH_USDT')
  markets: list[MarginMarket] = [await venue.perp_market(f'perp:{id}') for id in ids]
  contracts.calls.clear()

  def counts() -> list[int]:
    """How many times each was asked."""
    reads = (pool, positions, contracts, orders, tiers)
    return [len(read.calls) for read in reads]

  await markets[0].margin(ttl=TTL)
  assert counts() == [1, 1, 1, 1, 1]
  await asyncio.gather(*(market.margin(ttl=TTL) for market in markets))
  assert counts() == [1, 1, 1, 1, 2]
  await markets[0].margin()
  assert counts() == [2, 2, 2, 2, 2]


@pytest.mark.usefixtures('account')
async def test_a_first_snapshot_asked_afresh(
  perp: PerpMarket, pool: Answers, positions: Answers, orders: Paged
):
  """The account is read once more a minute, for its modes."""
  await perp.margin()
  assert [len(read.calls) for read in (pool, positions, orders)] == [2, 1, 1]
