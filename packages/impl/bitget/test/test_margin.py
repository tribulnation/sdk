"""Margin snapshots of spot pairs: what they size, which accounts they refuse and what
they ask. Margin pairs and perpetuals have none."""

from datetime import timedelta
from decimal import Decimal
from typing_extensions import TYPE_CHECKING, Any
import time

import httpx
import pytest

from tribulnation.bitget.market import MarginMarket, PerpMarket, SpotMarket
from tribulnation.sdk.core import NotSupported

if TYPE_CHECKING:
  from conftest import FakeMargin, FakeSpot

TTL = timedelta(minutes=1)
UNUSED: dict[str, Any] = {'imr': '0', 'mmr': '0', 'positionValue': '0'}
"""The margin figures of a pool that only trades spot."""
D = Decimal


@pytest.fixture
def pool(spot_fake: 'FakeSpot', monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
  """Fields to change in the pool's answer; `LIT` and `USDT` change those of a coin."""
  spot_fake.lit.free = D(10)
  changes: dict[str, Any] = {**UNUSED}
  answer = spot_fake.answer

  def changed(data: Any) -> httpx.Response:
    """The answer with `changes`, when it is the pool."""
    if 'effEquity' in data:
      whole: dict[str, Any] = {**data, **changes}
      rows = [{**row, **changes.get(row['coin'], {})} for row in whole['assets']]
      return answer({**whole, 'assets': rows})
    return answer(data)

  monkeypatch.setattr(spot_fake, 'answer', changed)
  return changes


def reads(fake: 'FakeSpot') -> int:
  """How often the balances were asked for."""
  return sum(path.endswith('account/assets') for _, path, _ in fake.requests)


async def test_unified_account(spot: SpotMarket, pool: dict[str, Any]):
  """A buy spends the free quote; a sell the free base, up to the position."""
  margin = await spot.margin()
  assert margin.available_qty('buy', D(2), D(0)) == 500
  assert margin.available_qty('sell', D(2), D(50)) == 10
  assert margin.available_qty('sell', D(2), D(4)) == 4
  assert margin.quote.collateral_id == 'bg:spot:USDT'


async def test_what_orders_lock_is_not_free(
  spot_fake: 'FakeSpot', spot: SpotMarket, pool: dict[str, Any]
):
  """It stays in the equity."""
  spot_fake.usdt.free, spot_fake.usdt.locked = D(400), D(600)
  margin = await spot.margin()
  assert (margin.quote.equity, margin.quote.free_collateral) == (1000, 400)


async def test_classic_account(classic_spot: SpotMarket):
  """Its spot wallet is apart from its futures."""
  margin = await classic_spot.margin()
  assert margin.available_qty('sell', D(2), D(50)) == 5
  assert margin.base.equity == 8
  assert margin.available_qty('buy', D(2), D(0)) == 0


async def test_refuses_a_restricted_amount(
  spot_fake: 'FakeSpot', classic_spot: SpotMarket, monkeypatch: pytest.MonkeyPatch
):
  """In a coin of the pair; Bitget sends none for a coin without a balance."""
  restricted: dict[str, Any] = {'limitAvailable': '1'}
  answer = spot_fake.answer

  def changed(data: list[dict[str, Any]]) -> httpx.Response:
    """The wallet with `restricted` in its rows."""
    return answer([{**row, **restricted} for row in data])

  monkeypatch.setattr(spot_fake, 'answer', changed)
  with pytest.raises(NotSupported, match='limitAvailable'):
    await classic_spot.margin()
  assert (await classic_spot.balances()).base.free == 5
  restricted.update(coin='BTC')
  await classic_spot.margin()
  restricted.update(coin='LIT', limitAvailable=None)
  await classic_spot.margin()


@pytest.mark.parametrize('field', ['imr', 'mmr', 'positionValue'])
async def test_refuses_margin_in_use(
  spot: SpotMarket, pool: dict[str, Any], field: str
):
  """Futures bound what spot orders can spend, by an amount that is not read."""
  pool[field] = '0.1'
  with pytest.raises(NotSupported, match='futures'):
    await spot.margin()
  assert (await spot.balances()).quote.free == 1000


async def test_refuses_a_debt(spot: SpotMarket, pool: dict[str, Any]):
  """In any coin of the pool."""
  pool['USDT'] = {'debt': '1'}
  with pytest.raises(NotSupported, match='debts'):
    await spot.margin()
  pool['USDT'] = {'coin': 'BTC', 'debt': '1'}
  with pytest.raises(NotSupported, match='debts'):
    await spot.margin()


async def test_refuses_a_bonus(spot: SpotMarket, pool: dict[str, Any]):
  """In either coin of the pair; one elsewhere is not in its balances."""
  for coin in ('LIT', 'USDT'):
    pool[coin] = {'bonus': '1'}
    with pytest.raises(NotSupported, match='bonus'):
      await spot.margin()
    del pool[coin]
  pool['USDT'] = {'coin': 'BTC', 'bonus': '1'}
  await spot.margin()


@pytest.mark.parametrize('uta', [True, False])
async def test_requests(
  spot_fake: 'FakeSpot',
  spot: SpotMarket,
  classic_spot: SpotMarket,
  pool: dict[str, Any],
  uta: bool,
):
  """One for all pairs of an account under a `ttl`, and one each without."""
  first = spot if uta else classic_spot
  row: Any = {**first.cache.spot['LITUSDT'], 'symbol': 'BTCUSDT', 'baseCoin': 'BTC'}
  first.cache.spot['BTCUSDT'] = row
  first.cache.read_at['SPOT'] = time.monotonic()
  second = SpotMarket(account=first.account, cache=first.cache, symbol='BTCUSDT')
  for market in (first, second):
    await market.margin(ttl=TTL)
    await market.balances(ttl=TTL)
  assert reads(spot_fake) == len(spot_fake.requests) == 1
  await first.margin()
  assert reads(spot_fake) == 2
  await first.balances()
  assert reads(spot_fake) == len(spot_fake.requests) == 3


async def test_no_margin_pairs_or_perpetuals(
  margin_fake: 'FakeMargin', margin: MarginMarket, market: PerpMarket
):
  """Bitget does not publish what it takes off what their orders can use."""
  asked = len(margin_fake.requests)
  for unsupported in (margin, market):
    with pytest.raises(NotSupported):
      await unsupported.margin()
  assert len(margin_fake.requests) == asked
