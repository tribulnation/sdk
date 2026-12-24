"""edgeX's public rows mapped onto SDK markets, rules, tickers, stats and funding."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from typing_extensions import Any

import pytest
from typed_edgex.core import client as typed_client

from tribulnation.edgex import EdgexMarket
from tribulnation.edgex.market import stats
from tribulnation.edgex.market.exchanges import EdgexPerpExchange
from tribulnation.sdk import Context
from tribulnation.sdk.core import ApiError, MissingData, NetworkError

from .conftest import SAMPLES, TICKERS, FakeEdgex, contract

FOUR_HOURS = timedelta(hours=4)
NEXT = datetime(2026, 12, 23, 20, tzinfo=timezone.utc)


def ticker(id: str, **overrides: Any) -> dict[str, Any]:
  """A REST ticker."""
  return {**SAMPLES['ticker'], 'contractId': id, **overrides}


def stream_ticker(id: str, **overrides: Any) -> dict[str, Any]:
  """A ticker of the stream."""
  return {**SAMPLES['stream_ticker'], 'contractId': id, **overrides}


async def test_markets_are_the_displayed_contracts(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """A hidden contract is not listed but opens; metadata is read once."""
  assert await exchange.markets() == ['BTCUSDC', 'ETHUSDC']
  assert (await exchange.market('OLDUSDC')).id == 'edgex:perp:OLDUSDC'
  assert len(edgex.asked('getMetaData')) == 1


async def test_unknown_ids_are_refused(edgex: FakeEdgex, exchange: EdgexPerpExchange):
  """Neither the numeric contract id nor another exchange opens anything."""
  with pytest.raises(ValueError, match='30000001'):
    await exchange.market('30000001')
  with pytest.raises(ValueError, match='spot'):
    await EdgexMarket(shared=exchange.shared).exchange('spot')


async def test_rules(edgex: FakeEdgex, exchange: EdgexPerpExchange):
  """Grid, size bounds, the band around the oracle price and the standard rates; `api`
  needs both trading and opening enabled."""
  rows = [
    contract('30000001', 'BTCUSDC', maxOrderBuyPriceRatio='0.1', minOrderSize='0.002'),
    contract('30000002', 'ETHUSDC', enableTrade=False),
    contract('30000003', 'OLDUSDC', enableOpenPosition=False),
  ]
  metadata: dict[str, Any] = {**SAMPLES['metadata'], 'contractList': rows}
  edgex.answers['getMetaData'] = lambda query: metadata
  rules = await exchange.rules('BTCUSDC')
  assert (rules.tick_size, rules.step_size) == (D('0.1'), D('0.001'))
  assert (rules.fixed_min_qty, rules.max_qty) == (D('0.002'), D('100'))
  assert (rules.rel_min_price, rules.rel_max_price) == (D('0.95'), D('1.1'))
  assert rules.fees is not None
  assert (rules.fees.maker_buy, rules.fees.taker_sell) == (D('0.0004'), D('0.00045'))
  assert (rules.fee_asset, rules.api) == ('USDC', True)
  assert rules.details['contract_id'] == '30000001'
  assert rules.details['max_position_size'] == 300
  assert rules.details['max_leverage'] == 100
  assert not (await exchange.rules('ETHUSDC')).api
  assert not (await exchange.rules('OLDUSDC')).api


async def test_rules_refetch_replaces_the_contracts(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """A refetch reads new rules, and forgets contracts edgeX no longer lists."""
  market = await exchange.market('BTCUSDC')
  metadata = SAMPLES['metadata']
  rows = [contract('30000001', 'BTCUSDC', tickSize='0.5')]
  edgex.answers['getMetaData'] = lambda query: {**metadata, 'contractList': rows}
  assert (await market.rules()).tick_size == D('0.1')
  assert (await market.rules(refetch=True)).tick_size == D('0.5')
  assert await exchange.markets() == ['BTCUSDC']


async def test_tickers(edgex: FakeEdgex, exchange: EdgexPerpExchange):
  """Every displayed contract by default; named ones may be hidden. A `0` or missing
  price is `None`, and rows of contracts missing from the metadata are dropped."""
  no_book = stream_ticker('30000002', lastPrice='0', bestBidPrice='0', size='0')
  del no_book['bestAskPrice']
  rows = [stream_ticker('30000001'), no_book, stream_ticker('30000003')]
  rows.append(stream_ticker('40000001', contractName='BTCUSDC_DC'))
  edgex.channels[TICKERS] = [('Snapshot', rows)]
  tickers = await exchange.tickers()
  assert list(tickers) == ['BTCUSDC', 'ETHUSDC']
  btc, eth = tickers['BTCUSDC'], tickers['ETHUSDC']
  assert (btc.last, btc.bid, btc.ask) == (D('46838.9'), D('46838.2'), D('46838.9'))
  assert (btc.bid_qty, btc.base_volume_24h) == (None, D('6648.624'))
  assert btc.quote_volume_24h == D('314132346.2129')
  assert (eth.last, eth.bid, eth.ask, eth.base_volume_24h) == (None, None, None, 0)
  assert list(await exchange.tickers(['OLDUSDC', 'NOPE'])) == ['OLDUSDC']


async def test_tickers_subscribe_once_per_fresh_read(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """Fresh reads take turns on the one channel, a `ttl` reuses the last answer, and no
  market means no request."""
  edgex.channels[TICKERS] = [('Snapshot', [stream_ticker('30000001')])]
  assert await exchange.tickers([]) == {}
  assert await exchange.perp_stats([]) == {}
  assert (edgex.requests, edgex.frames) == ([], [])
  both = await asyncio.gather(exchange.tickers(), exchange.tickers())
  assert [list(tickers) for tickers in both] == [['BTCUSDC'], ['BTCUSDC']]
  await exchange.tickers(ttl=timedelta(minutes=1))
  assert edgex.frames == [('subscribe', TICKERS), ('unsubscribe', TICKERS)] * 2


async def test_ticker_updates_are_not_a_snapshot(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """Updates have no bid or ask, so a first message that is one fails, and leaves."""
  edgex.channels[TICKERS] = [('changed', [stream_ticker('30000001')])]
  with pytest.raises(ApiError, match='snapshot'):
    await exchange.tickers()
  assert edgex.frames[-1] == ('unsubscribe', TICKERS)


async def test_a_silent_ticker_channel_frees_the_next_read(
  edgex: FakeEdgex, exchange: EdgexPerpExchange, monkeypatch: pytest.MonkeyPatch
):
  """Accepted but never answered: it fails in time, and leaves the channel."""
  monkeypatch.setattr(stats, 'SNAPSHOT_TIMEOUT', 0.1)
  edgex.channels[TICKERS] = []
  with pytest.raises(NetworkError, match='snapshot'):
    await asyncio.wait_for(exchange.tickers(), 5)
  assert edgex.frames[-1] == ('unsubscribe', TICKERS)
  edgex.channels[TICKERS] = [('Snapshot', [stream_ticker('30000001')])]
  assert list(await exchange.tickers()) == ['BTCUSDC']


async def test_perp_stats_and_next_funding_share_one_request(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """Funding is the forecast, at the next settlement, with the contract's interval."""
  rows = [ticker('30000001'), ticker('30000002')]
  edgex.answers['getTicker'] = lambda query: rows
  ttl = timedelta(minutes=1)
  stats = await exchange.perp_stats(ttl=ttl)
  btc = stats['BTCUSDC']
  assert (btc.index, btc.open_interest) == (D('46843.8781058808'), D('3429.931'))
  assert btc.mark == D('46795.290544996310473849')
  assert (btc.funding, btc.next_funding_time) == (D('-0.00005057'), NEXT)
  assert btc.funding_interval == FOUR_HOURS
  assert stats['ETHUSDC'].funding_interval == timedelta(hours=1)
  funding = await exchange.next_funding('BTCUSDC', ttl=ttl)
  assert (funding.rate, funding.time) == (D('-0.00005057'), NEXT)
  assert (funding.interval, funding.premium) == (FOUR_HOURS, None)
  assert edgex.asked('getTicker') == [{}]
  with pytest.raises(MissingData) as missing:
    await exchange.next_funding('OLDUSDC', ttl=ttl)
  assert (missing.value.market_id, missing.value.field) == ('OLDUSDC', 'next_funding')


async def test_index_reads_one_contract(edgex: FakeEdgex, exchange: EdgexPerpExchange):
  """The index is the contract's own fresh request; no row is missing data."""
  rows: dict[str, list[dict[str, Any]]] = {
    '30000001': [ticker('30000001')],
    '30000002': [],
  }
  edgex.answers['getTicker'] = lambda query: rows[query['contractId']]
  assert await exchange.index('BTCUSDC') == D('46843.8781058808')
  with pytest.raises(MissingData) as missing:
    await exchange.index('ETHUSDC')
  assert missing.value.field == 'index'


async def test_requests_are_translated_and_retried(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """A server failure is an `ApiError`, and one request is the retry unit."""
  edgex.answers['getTicker'] = lambda query: [ticker('30000001')]
  await exchange.markets()
  edgex.statuses = [500]
  with pytest.raises(ApiError):
    await exchange.index('BTCUSDC')
  edgex.statuses = [500]
  with Context().retried(ApiError, max_retries=1, base_delay=0).use():
    assert await exchange.index('BTCUSDC') == D('46843.8781058808')
  assert len(edgex.asked('getTicker')) == 3


async def test_tests_cannot_leave_this_machine(
  edgex: FakeEdgex, monkeypatch: pytest.MonkeyPatch
):
  """A client on edgeX's own host fails before connecting."""
  monkeypatch.setattr(typed_client, 'API_URL', 'https://edgex-prod-v2.edgex.exchange')
  async with EdgexMarket.new(public=True) as venue:
    with pytest.raises(NetworkError):
      await venue.perp.markets()
