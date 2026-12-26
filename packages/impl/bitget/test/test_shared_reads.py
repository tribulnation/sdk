"""Account reads shared by every market of a client: fees, `account.settings`.

In a gateway every task's markets share one client, so restarting tasks must not each
ask again (Bitget answers a burst of them with 429).
"""

from datetime import timedelta
from decimal import Decimal
from typing_extensions import TYPE_CHECKING, Any
from unittest.mock import AsyncMock
import asyncio

import pytest
from typed_bitget import Bitget
from typed_bitget.uta.account.all_fee_rates import AllFeeRates

from tribulnation.bitget.core import SdkMixin
from tribulnation.bitget.market import PerpMarket, SpotMarket
from tribulnation.bitget.market.impl.mixin import Cache
from tribulnation.sdk.core import MissingData

if TYPE_CHECKING:
  from conftest import FakeBitget

RATES: list[dict[str, Any]] = [
  {'symbol': s, 'makerFeeRate': Decimal('0.0002'), 'takerFeeRate': Decimal('0.0006')}
  for s in ('BTCUSDT', 'ETHUSDT')
]


def settings_reads(fake: 'FakeBitget') -> int:
  return sum('account/settings' in path for _, path, _ in fake.requests)


async def test_fees_are_read_once_per_product_until_refetched(
  monkeypatch: pytest.MonkeyPatch,
):
  request = AsyncMock(return_value=RATES)
  monkeypatch.setattr(AllFeeRates, 'all_fee_rates', request)
  account = SdkMixin(client=Bitget.new(public=True), uta=True)
  cache = Cache()
  a, b = (
    PerpMarket(account=account, cache=cache, symbol=s) for s in ('BTCUSDT', 'ETHUSDT')
  )
  spot = SpotMarket(account=account, cache=cache, symbol='BTCUSDT')
  first = await asyncio.gather(a.fees(), b.fees())
  assert first[0] == first[1]
  assert request.await_count == 1
  await a.fees()
  assert request.await_count == 1
  await spot.fees()
  assert request.await_count == 2
  await asyncio.gather(a.fees(refetch=True), b.fees(refetch=True))
  assert request.await_count == 3


async def test_a_symbol_listed_after_the_fees_were_read_is_found(
  monkeypatch: pytest.MonkeyPatch,
):
  """The kept table lacks it, so it is read again, but not on every call: a symbol
  Bitget has no rate for must not spend the 3 fee reads a second it allows."""
  new: dict[str, Any] = {**RATES[0], 'symbol': 'NEWUSDT'}
  request = AsyncMock(side_effect=[RATES, RATES, [*RATES, new]])
  monkeypatch.setattr(AllFeeRates, 'all_fee_rates', request)
  account, cache = SdkMixin(client=Bitget.new(public=True), uta=True), Cache()
  old, listed = (
    PerpMarket(account=account, cache=cache, symbol=s) for s in ('BTCUSDT', 'NEWUSDT')
  )
  key = ('fees', 'USDT-FUTURES')

  def age_table():
    started, table = cache.reads.answers[key]
    cache.reads.answers[key] = (started - 61, table)

  await old.fees()
  for _ in range(2):  # Read within the last minute: not asked again.
    with pytest.raises(MissingData, match='NEWUSDT'):
      await listed.fees()
  assert request.await_count == 1
  age_table()
  for _ in range(2):  # Asked once more, still without it.
    with pytest.raises(MissingData, match='NEWUSDT'):
      await listed.fees()
  assert request.await_count == 2
  age_table()
  await asyncio.gather(listed.fees(), listed.fees())
  await old.fees()
  assert request.await_count == 3


async def test_a_failed_fee_read_is_not_kept(monkeypatch: pytest.MonkeyPatch):
  request = AsyncMock(side_effect=[RuntimeError('429'), RATES])
  monkeypatch.setattr(AllFeeRates, 'all_fee_rates', request)
  market = PerpMarket(
    account=SdkMixin(client=Bitget.new(public=True), uta=True), symbol='BTCUSDT'
  )
  with pytest.raises(Exception):
    await market.fees()
  await market.fees()
  assert request.await_count == 2


async def test_leverage_reads_share_account_settings(
  fake: 'FakeBitget', market: PerpMarket
):
  ttl = timedelta(minutes=1)
  values = await asyncio.gather(*(market.leverage(ttl=ttl) for _ in range(8)))
  assert values == [5] * 8
  assert settings_reads(fake) == 1
  await market.leverage(ttl=ttl)
  assert settings_reads(fake) == 1
  await market.leverage()
  assert settings_reads(fake) == 2


async def test_set_leverage_drops_the_shared_settings(
  fake: 'FakeBitget', market: PerpMarket
):
  ttl = timedelta(minutes=1)
  assert await market.leverage(ttl=ttl) == 5
  await market.set_leverage(Decimal(3))
  assert await market.leverage(ttl=ttl) == 3
