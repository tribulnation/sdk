"""Leverage, and how much more can be opened."""

from datetime import timedelta
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_gate.core.envelope import error as gate_error
from tribulnation.sdk.core import ApiError, LeverageNotSet, MissingData
from tribulnation.sdk.market import (
  PerpMarket,
  RemainingPositionLimit,
)

from .fakes import FUTURES, POSITION, Answers, Api, Paged, without


async def test_leverage(
  perp: PerpMarket, api: Api, futures: Answers, positions: Answers
):
  """`lever`, not `leverage`, which is 0 in cross margin; of a flat contract as well."""
  assert await perp.leverage() == 20
  positions.rows = []
  single = api('futures.position', Answers({**POSITION, 'lever': Decimal(3)}))
  assert await perp.leverage() == 3
  assert single.calls == [{'args': ('BTC_USDT',), 'settle': 'usdt'}]


async def test_no_leverage(
  perp: PerpMarket, api: Api, futures: Answers, positions: Answers
):
  """It is never guessed."""
  zero: dict[str, Any] = {**POSITION, 'lever': Decimal(0)}
  for row in (without(POSITION, 'lever'), zero):
    positions.rows = [row]
    with pytest.raises(MissingData):
      await perp.leverage()
  positions.rows = []
  api('futures.position', Answers(gate_error('POSITION_NOT_FOUND', 'why', status=400)))
  with pytest.raises(LeverageNotSet):
    await perp.leverage()


@pytest.mark.parametrize('mode', ['cross', 'isolated'])
async def test_setting_the_leverage(
  perp: PerpMarket, api: Api, futures: Answers, positions: Answers, mode: str
):
  """The margin mode stays, and an old read is not reused."""
  positions.rows = [{**POSITION, 'pos_margin_mode': mode}]
  await perp.leverage()
  sets = api('futures.update_contract_position_leverage', Answers({}))
  await perp.set_leverage(Decimal(5))
  assert sets.calls == [
    {'args': ('BTC_USDT',), 'leverage': 5, 'margin_mode': mode, 'settle': 'usdt'}
  ]
  positions.rows = [{**POSITION, 'lever': Decimal(5)}]
  assert await perp.leverage(ttl=timedelta(hours=1)) == 5


async def test_the_notional_after_setting_the_leverage(
  perp: PerpMarket, api: Api, futures: Answers, positions: Answers
):
  """The free margin changes with it, so an old read is not reused either."""
  hour = timedelta(hours=1)
  assert await perp.available_notional(ttl=hour) == 700 * 20
  api('futures.update_contract_position_leverage', Answers({}))
  await perp.set_leverage(Decimal(5))
  futures.rows = {**FUTURES, 'cross_available': Decimal(100)}
  positions.rows = [{**POSITION, 'lever': Decimal(5)}]
  assert await perp.available_notional(ttl=hour) == 100 * 5


@pytest.mark.parametrize('leverage', ['0', '-1', '2.5', '51', 'NaN'])
async def test_invalid_leverages(
  perp: PerpMarket, api: Api, futures: Answers, positions: Answers, leverage: str
):
  """Refused before anything is sent."""
  sets = api('futures.update_contract_position_leverage', Answers({}))
  with pytest.raises(ValueError):
    await perp.set_leverage(Decimal(leverage))
  assert sets.calls == []


async def test_a_leverage_that_was_already_set(
  perp: PerpMarket, api: Api, futures: Answers, positions: Answers
):
  """Gate's refusal is a success only if the leverage is the one asked."""
  error = gate_error('NO_CHANGE', 'why', status=400)
  api('futures.update_contract_position_leverage', Answers(error))
  await perp.set_leverage(Decimal(20))
  with pytest.raises(ApiError, match='NO_CHANGE'):
    await perp.set_leverage(Decimal(21))


async def test_available_notional(
  perp: PerpMarket, futures: Answers, positions: Answers
):
  """Free in the pool, or in the account for an isolated contract."""
  assert await perp.available_notional() == 700 * 20
  positions.rows = [{**POSITION, 'pos_margin_mode': 'isolated'}]
  assert await perp.available_notional() == 900 * 20


def tier(limit: int, leverage: int) -> dict[str, Any]:
  """One tier."""
  return {'risk_limit': Decimal(limit), 'leverage_max': Decimal(leverage)}


TIERS = [tier(1000, 50), tier(2000, 20), tier(9000, 10)]
RESTING: list[dict[str, Any]] = [
  {'id': 1, 'contract': 'BTC_USDT', 'size': Decimal(300), 'left': Decimal(100)},
  {'id': 2, 'contract': 'BTC_USDT', 'size': Decimal(-20), 'left': Decimal(-10)},
  {'id': 3, 'contract': 'ETH_USDT', 'size': Decimal(900), 'left': Decimal(900)},
]


async def test_the_position_limit(
  perp: PerpMarket, api: Api, futures: Answers, positions: Answers
):
  """Of the tier at the leverage, 2000 USDT at 20. One contract is worth 1.01 USDT: the
  short of 5 and the orders take their own direction."""
  tiers = api('futures.risk_limit_tiers', Answers(TIERS))
  orders = api('futures.orders_paged', Paged([RESTING]))
  assert await perp.remaining_position_limit() == RemainingPositionLimit(
    long=2000 - 100 * Decimal('1.01'), short=2000 - 15 * Decimal('1.01')
  )
  assert tiers.calls == [{'args': ('usdt',), 'contract': 'BTC_USDT'}]
  assert orders.calls[0]['contract'] is None


async def test_the_limits_of_the_accounts_own_table(
  perp: PerpMarket, api: Api, futures: Answers, positions: Answers
):
  """When Gate names one."""
  positions.rows = [{**POSITION, 'size': Decimal(0), 'risk_limit_table': 'VIP'}]
  api('futures.orders_paged', Paged([[]]))
  table = api('futures.risk_limit_table', Answers([tier(5000, 20)]))
  limit = await perp.remaining_position_limit()
  assert (limit.long, limit.short) == (5000, 5000)
  assert table.calls == [{'args': ('VIP',), 'settle': 'usdt'}]


async def test_a_limit_that_is_used_up(
  perp: PerpMarket, api: Api, futures: Answers, positions: Answers
):
  """Never negative."""
  positions.rows = [{**POSITION, 'size': Decimal(3000)}]
  api('futures.orders_paged', Paged([[]]))
  api('futures.risk_limit_tiers', Answers(TIERS))
  limit = await perp.remaining_position_limit()
  assert (limit.long, limit.short) == (0, 2000)


async def test_no_position_limits(
  perp: PerpMarket, api: Api, futures: Answers, positions: Answers
):
  """No tiers is not no limit."""
  api('futures.orders_paged', Paged([[]]))
  api('futures.risk_limit_tiers', Answers([]))
  with pytest.raises(MissingData):
    await perp.remaining_position_limit()
