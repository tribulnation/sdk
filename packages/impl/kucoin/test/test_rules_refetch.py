"""Rules refreshes read one instrument, concurrent full-list refreshes share a download,
and discovery reloads the full list once it is older than `LIST_TTL`."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from typing_extensions import cast
from typed_core.exceptions import ApiError as TypedApiError
from typed_kucoin import KuCoin
from typed_kucoin.schemas import FuturesContract, SpotSymbol

from tribulnation.kucoin.market.common import LIST_TTL, Scope, Shared
from tribulnation.kucoin.market.exchanges import LinearPerpExchange, SpotExchange
from tribulnation.kucoin.market.perp import LinearPerpMarket
from tribulnation.kucoin.market.spot import SpotMarket
from tribulnation.kucoin.market.uta import UtaPerpMarket, UtaSpotMarket
from tribulnation.sdk import ApiError

D = Decimal


def contract(symbol: str = 'XBTUSDTM', **overrides: object) -> FuturesContract:
  """The contract fields the adapter reads, in venue-native units."""
  return cast(
    FuturesContract,
    dict(
      symbol=symbol,
      expireDate=None,
      isInverse=False,
      quoteCurrency='USDT',
      settleCurrency='USDT',
      multiplier=0.001,
      status='Open',
      lotSize=1,
      tickSize=0.1,
      maxOrderQty=100000,
    )
    | overrides,
  )


def pair(symbol: str = 'BTC-USDT', **overrides: object) -> SpotSymbol:
  """The spot pair fields the adapter reads."""
  return cast(
    SpotSymbol,
    dict(
      symbol=symbol,
      baseCurrency=symbol.split('-')[0],
      quoteCurrency='USDT',
      enableTrading=True,
      feeCurrency='USDT',
      priceIncrement=D('0.1'),
      baseIncrement=D('0.000001'),
      baseMinSize=D('0.00001'),
      baseMaxSize=D('1000'),
      minFunds=D('0.1'),
    )
    | overrides,
  )


def unlisted(code: str) -> TypedApiError:
  """The envelope error KuCoin answers for a symbol it does not list."""
  return TypedApiError(code, 'does not exist', {'code': code, 'msg': 'does not exist'})


def shared_with(*, spot: object = None, futures: object = None) -> Shared:
  """A Classic public owner over a fake client, with both lists already loaded."""
  return Shared(
    client=cast(KuCoin, SimpleNamespace(spot=spot, futures=futures)),
    spot={'BTC-USDT': pair(), 'ETH-USDT': pair('ETH-USDT')},
    perp={'XBTUSDTM': contract(), 'ETHUSDTM': contract('ETHUSDTM')},
    mode='classic',
    order_transport='rest',
  )


def perp_market(cls: type[LinearPerpMarket], shared: Shared) -> LinearPerpMarket:
  """A Classic or UTA linear perpetual on XBTUSDTM."""
  return cls(shared=shared, symbol='XBTUSDTM', contract_multiplier=D('.001'))


@pytest.mark.parametrize('cls', [LinearPerpMarket, UtaPerpMarket])
async def test_perp_rules_refetch_reads_only_its_contract(cls: type[LinearPerpMarket]):
  """The refresh calls the one-contract endpoint and updates only that cache entry."""
  api = SimpleNamespace(
    all_symbols=AsyncMock(),
    symbol=AsyncMock(return_value=contract(tickSize=0.5, maxOrderQty=2000)),
  )
  shared = shared_with(futures=api)
  other = shared.perp['ETHUSDTM']
  market = perp_market(cls, shared)
  assert (await market.rules()).tick_size == D('0.1')
  api.symbol.assert_not_called()
  rules = await market.rules(refetch=True)
  api.symbol.assert_awaited_once_with('XBTUSDTM')
  api.all_symbols.assert_not_called()
  assert rules.tick_size == D('0.5') and rules.max_qty == 2
  assert (
    rules.details == shared.perp['XBTUSDTM'] == contract(tickSize=0.5, maxOrderQty=2000)
  )
  assert shared.perp['ETHUSDTM'] is other
  assert (await market.rules()).tick_size == D('0.5')
  assert api.symbol.await_count == 1


@pytest.mark.parametrize('cls', [SpotMarket, UtaSpotMarket])
async def test_spot_rules_refetch_reads_only_its_pair(cls: type[SpotMarket]):
  """The refresh calls the one-pair endpoint and updates only that cache entry."""
  api = SimpleNamespace(
    all_symbols=AsyncMock(),
    symbol=AsyncMock(return_value=pair(enableTrading=False)),
  )
  shared = shared_with(spot=api)
  other = shared.spot['ETH-USDT']
  market = cls(shared=shared, symbol='BTC-USDT')
  rules = await market.rules(refetch=True)
  api.symbol.assert_awaited_once_with('BTC-USDT')
  api.all_symbols.assert_not_called()
  assert rules.api is False
  assert shared.spot['BTC-USDT']['enableTrading'] is False
  assert shared.spot['ETH-USDT'] is other


async def test_first_refetch_loads_the_complete_list():
  """With nothing cached yet, a refresh loads every contract once, as before."""
  api = SimpleNamespace(
    all_symbols=AsyncMock(return_value=[contract(), contract('ETHUSDTM')]),
    symbol=AsyncMock(),
  )
  shared = shared_with(futures=api)
  shared.perp.clear()
  rules = await perp_market(LinearPerpMarket, shared).rules(refetch=True)
  assert rules.tick_size == D('0.1')
  api.all_symbols.assert_awaited_once()
  api.symbol.assert_not_called()
  assert set(shared.perp) == {'XBTUSDTM', 'ETHUSDTM'}


@pytest.mark.parametrize(
  'answer',
  [
    {'return_value': contract(status='Paused')},
    {'return_value': contract(expireDate=1)},
    {'side_effect': unlisted('404000')},
  ],
)
async def test_contract_no_longer_trading_leaves_the_cache(answer: dict[str, object]):
  """A closed, changed or delisted contract drops out, as a full refetch dropped it."""
  api = SimpleNamespace(all_symbols=AsyncMock(), symbol=AsyncMock(**answer))
  shared = shared_with(futures=api)
  with pytest.raises(KeyError):
    await perp_market(LinearPerpMarket, shared).rules(refetch=True)
  assert set(shared.perp) == {'ETHUSDTM'}
  api.all_symbols.assert_not_called()


async def test_unlisted_spot_pair_leaves_the_cache():
  """A pair the venue no longer lists drops out, as a full refetch dropped it."""
  api = SimpleNamespace(
    all_symbols=AsyncMock(), symbol=AsyncMock(side_effect=unlisted('900001'))
  )
  shared = shared_with(spot=api)
  with pytest.raises(KeyError):
    await SpotMarket(shared=shared, symbol='BTC-USDT').rules(refetch=True)
  assert set(shared.spot) == {'ETH-USDT'}


async def test_failed_refetch_keeps_the_cached_contract():
  """Other errors propagate and leave the cache as it was."""
  error = TypedApiError('500000', 'Internal error', {'code': '500000'})
  api = SimpleNamespace(all_symbols=AsyncMock(), symbol=AsyncMock(side_effect=error))
  shared = shared_with(futures=api)
  market = perp_market(LinearPerpMarket, shared)
  with pytest.raises(ApiError):
    await market.rules(refetch=True)
  assert shared.perp['XBTUSDTM'] == contract()
  assert (await market.rules()).tick_size == D('0.1')


async def test_concurrent_full_list_refetches_share_one_download():
  """Refreshes queued behind an in-flight download reuse it."""
  release = asyncio.Event()
  started = asyncio.Event()

  async def download() -> list[FuturesContract]:
    """Hold the download open until every caller is waiting."""
    started.set()
    await release.wait()
    return [contract(tickSize=0.5), contract('ETHUSDTM')]

  api = SimpleNamespace(all_symbols=AsyncMock(side_effect=download))
  shared = shared_with(futures=api)
  first = asyncio.ensure_future(shared.perp_symbols(refetch=True))
  await started.wait()
  rest = [asyncio.ensure_future(shared.perp_symbols(refetch=True)) for _ in range(4)]
  await asyncio.sleep(0)
  release.set()
  results = await asyncio.gather(first, *rest)
  api.all_symbols.assert_awaited_once()
  assert all(r is shared.perp for r in results)
  assert shared.perp['XBTUSDTM']['tickSize'] == 0.5


@pytest.mark.parametrize('scope', ['spot', 'perp'])
async def test_sequential_full_list_refetches_each_download(scope: Scope):
  """Only a refetch that waited on an in-flight download reuses it; one made after the
  last download finished asks afresh, and a plain read never downloads."""
  endpoint = AsyncMock(return_value=[pair()] if scope == 'spot' else [contract()])
  api = SimpleNamespace(all_symbols=endpoint)
  shared = shared_with(spot=api) if scope == 'spot' else shared_with(futures=api)
  read = shared.spot_symbols if scope == 'spot' else shared.perp_symbols
  for count in [1, 2, 3]:
    await read(refetch=True)
    assert endpoint.await_count == count
  await read()
  assert endpoint.await_count == 3


async def test_failed_download_is_not_shared():
  """Callers queued behind a failed download try again rather than reuse nothing."""
  release = asyncio.Event()
  calls = [0]

  async def download() -> list[FuturesContract]:
    """Fail the first download once every caller is queued; then succeed."""
    calls[0] += 1
    if calls[0] == 1:
      await release.wait()
      raise TypedApiError('500000', 'Internal error', {'code': '500000'})
    return [contract(tickSize=0.5)]

  api = SimpleNamespace(all_symbols=AsyncMock(side_effect=download))
  shared = shared_with(futures=api)
  first = asyncio.ensure_future(shared.perp_symbols(refetch=True))
  await asyncio.sleep(0)
  second = asyncio.ensure_future(shared.perp_symbols(refetch=True))
  await asyncio.sleep(0)
  release.set()
  with pytest.raises(ApiError):
    await first
  assert (await second)['XBTUSDTM']['tickSize'] == 0.5
  assert api.all_symbols.await_count == 2


def age(shared: Shared, scope: Scope, seconds: float):
  """Pretend the last download of `scope`'s list started `seconds` ago."""
  shared.loaded_at[scope] = asyncio.get_running_loop().time() - seconds


async def test_discovery_reloads_the_spot_list_after_ttl():
  """A pair listed after the first load appears, and a delisted one leaves, once the list
  is older than `LIST_TTL`; within it, discovery serves the cache."""
  endpoint = AsyncMock(side_effect=[[pair()], [pair(), pair('SOL-USDT')]])
  shared = shared_with(spot=SimpleNamespace(all_symbols=endpoint))
  shared.spot.clear()
  exchange = SpotExchange(shared=shared)
  assert await exchange.markets() == ['BTC-USDT']
  age(shared, 'spot', LIST_TTL.total_seconds() - 60)
  assert await exchange.markets() == ['BTC-USDT']
  with pytest.raises(ValueError):
    await exchange.market('SOL-USDT')
  assert endpoint.await_count == 1
  age(shared, 'spot', LIST_TTL.total_seconds())
  assert await exchange.markets() == ['BTC-USDT', 'SOL-USDT']
  assert (await exchange.market('SOL-USDT')).symbol == 'SOL-USDT'
  assert endpoint.await_count == 2


async def test_discovery_reloads_the_perp_list_after_ttl():
  """The same holds for perpetuals, including a contract the venue stopped listing."""
  endpoint = AsyncMock(
    side_effect=[[contract(), contract('ETHUSDTM')], [contract(), contract('SOLUSDTM')]]
  )
  shared = shared_with(futures=SimpleNamespace(all_symbols=endpoint))
  shared.perp.clear()
  exchange = LinearPerpExchange(shared=shared)
  assert await exchange.markets() == ['XBTUSDTM', 'ETHUSDTM']
  age(shared, 'perp', LIST_TTL.total_seconds())
  assert await exchange.markets() == ['XBTUSDTM', 'SOLUSDTM']
  with pytest.raises(ValueError):
    await exchange.market('ETHUSDTM')
  assert endpoint.await_count == 2


async def test_rules_reads_within_ttl_never_download_the_list():
  """Rules refreshes inside `LIST_TTL` stay on the one-instrument endpoint; a list given
  at construction has no load time and is kept until a refetch."""
  api = SimpleNamespace(all_symbols=AsyncMock(), symbol=AsyncMock(return_value=contract()))
  shared = shared_with(futures=api)
  market = perp_market(LinearPerpMarket, shared)
  for _ in range(3):
    await market.rules(refetch=True)
  assert await LinearPerpExchange(shared=shared).markets() == ['XBTUSDTM', 'ETHUSDTM']
  assert api.symbol.await_count == 3
  api.all_symbols.assert_not_called()
