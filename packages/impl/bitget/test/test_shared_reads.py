"""Account reads shared by every market of a client: fees per symbol, `account.settings`.

In a gateway every task's markets share one client, so restarting tasks must not each
ask again (Bitget answers a burst of them with 429).
"""

from datetime import timedelta
from decimal import Decimal
from typing_extensions import TYPE_CHECKING
from unittest.mock import AsyncMock
import asyncio

import pytest
from typed_bitget import Bitget
from typed_bitget.uta.account.fee_rate import FeeRateEndpoint

from tribulnation.bitget.core import SdkMixin
from tribulnation.bitget.market import PerpMarket
from tribulnation.bitget.market.impl.mixin import Cache

if TYPE_CHECKING:
  from conftest import FakeBitget

RATES = {'makerFeeRate': Decimal('0.0002'), 'takerFeeRate': Decimal('0.0006')}


def settings_reads(fake: 'FakeBitget') -> int:
  return sum('account/settings' in path for _, path, _ in fake.requests)


async def test_fees_are_read_once_per_symbol_until_refetched(
  monkeypatch: pytest.MonkeyPatch,
):
  request = AsyncMock(return_value=RATES)
  monkeypatch.setattr(FeeRateEndpoint, 'fee_rate', request)
  account = SdkMixin(client=Bitget.new(public=True), uta=True)
  cache = Cache()
  a, b = (PerpMarket(account=account, cache=cache, symbol='BTCUSDT') for _ in range(2))
  other = PerpMarket(account=account, cache=cache, symbol='ETHUSDT')
  first = await asyncio.gather(a.fees(), b.fees())
  assert first[0] == first[1]
  assert request.await_count == 1
  await a.fees()
  assert request.await_count == 1
  await other.fees()
  assert request.await_count == 2
  await b.fees(refetch=True)
  assert request.await_count == 3


async def test_a_failed_fee_read_is_not_kept(monkeypatch: pytest.MonkeyPatch):
  request = AsyncMock(side_effect=[RuntimeError('429'), RATES])
  monkeypatch.setattr(FeeRateEndpoint, 'fee_rate', request)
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
