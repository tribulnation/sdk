"""Tickers and statistics of whole exchanges."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_okx import OKX
from tribulnation.sdk.core import MissingData
from tribulnation.sdk.market import PerpMarket
from tribulnation.okx import OkxMarket

from .trading_fakes import Answers

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
SWAP = 'BTC-USDT-SWAP'
XPERP = 'BTC-USD_UM_XPERP-310404'


def ticker(id: str, **fields: Any) -> dict[str, Any]:
  """A ticker whose sizes are 200, in OKX's units."""
  return {
    'instId': id,
    'last': Decimal(10),
    'bidPx': Decimal(9),
    'askPx': Decimal(11),
    'bidSz': Decimal(200),
    'askSz': Decimal(200),
    'vol24h': Decimal(200),
    'volCcy24h': Decimal(2000),
    **fields,
  }


async def test_tickers(client: OKX, monkeypatch: pytest.MonkeyPatch, venue: OkxMarket):
  """In base units, of listed markets. A side without a price has no size."""
  rows = {
    'SPOT': [ticker('BTC-USDC'), ticker('GONE-USDC')],
    'SWAP': [ticker(SWAP, bidPx='', bidSz=Decimal(0))],
    'FUTURES': [ticker(XPERP), ticker('BTC-USD-260327')],
  }
  tickers = Answers(rows.__getitem__)
  monkeypatch.setattr(client.market, 'tickers', tickers)
  spot = await venue.spot_exchange('spot')
  [(id, pair)] = (await spot.tickers()).items()
  assert id == 'BTC-USDC'
  assert (pair.last, pair.bid, pair.ask) == (10, 9, 11)
  assert (pair.bid_qty, pair.base_volume_24h, pair.quote_volume_24h) == (200, 200, 2000)
  perp = await venue.perp_exchange('perp')
  contracts = await perp.tickers()
  assert set(contracts) == {SWAP, XPERP}
  swap = contracts[SWAP]
  assert (swap.bid, swap.bid_qty, swap.ask_qty) == (None, None, 2)
  assert (swap.base_volume_24h, swap.quote_volume_24h) == (2, None)
  assert contracts[XPERP].ask_qty == Decimal('0.02')
  assert set(await perp.tickers([XPERP, 'NOPE'])) == {XPERP}
  calls = len(tickers.calls)
  assert await perp.tickers([]) == {} and await spot.tickers([]) == {}
  assert len(tickers.calls) == calls


async def test_tickers_are_shared(
  client: OKX, monkeypatch: pytest.MonkeyPatch, venue: OkxMarket
):
  """For as long as the caller allows."""
  tickers = Answers([])
  monkeypatch.setattr(client.market, 'tickers', tickers)
  perp = await venue.perp_exchange('perp')
  for _ in range(2):
    await perp.tickers(ttl=timedelta(minutes=1))
  assert len(tickers.calls) == 2


async def test_statistics(
  client: OKX, monkeypatch: pytest.MonkeyPatch, venue: OkxMarket
):
  """Seven requests; a contract without an index is left out. The funding of one market
  does not depend on the request for all of them, which the EEA site often refuses."""
  indexes: dict[str, list[Any]] = {
    'USD': [{'instId': 'BTC-USD', 'idxPx': Decimal(100)}],
    'USDT': [{'instId': 'BTC-USDT', 'idxPx': Decimal(101)}],
  }
  marks: dict[str, list[Any]] = {
    'SWAP': [{'instId': SWAP, 'markPx': Decimal(102)}],
    'FUTURES': [{'instId': XPERP, 'markPx': ''}],
  }
  interest: dict[str, list[Any]] = {
    'SWAP': [{'instId': SWAP, 'oi': Decimal(500)}],
    'FUTURES': [],
  }
  funding: list[Any] = [
    {
      'instId': SWAP,
      'fundingRate': Decimal('0.0001'),
      'fundingTime': NOW,
      'nextFundingTime': NOW + timedelta(hours=8),
    }
  ]
  reads = {
    'index_tickers': Answers(indexes.__getitem__),
    'mark_price': Answers(marks.__getitem__),
    'open_interest': Answers(interest.__getitem__),
    'funding_rate': Answers(funding),
  }
  for name, answers in reads.items():
    monkeypatch.setattr(client.public, name, answers)
  perp = await venue.perp_exchange('perp')
  stats = await perp.perp_stats()
  assert sum(len(read.calls) for read in reads.values()) == 7
  swap, xperp = stats[SWAP], stats[XPERP]
  assert (swap.index, swap.mark, swap.funding) == (101, 102, Decimal('0.0001'))
  assert (swap.next_funding_time, swap.funding_interval) == (NOW, timedelta(hours=8))
  assert swap.open_interest == 5
  assert (xperp.index, xperp.mark, xperp.funding) == (100, None, None)
  assert xperp.open_interest is None
  indexes['USD'][0]['idxPx'] = ''
  assert set(await perp.perp_stats()) == {SWAP}
  assert await perp.perp_stats([]) == await perp.perp_stats(['NOPE']) == {}
  one = await perp.perp_stats([SWAP, 'NOPE'])
  assert one[SWAP].funding == Decimal('0.0001')
  asked = [call['args'] for call in reads['funding_rate'].calls]
  assert asked == [('ANY',), ('ANY',), (SWAP,)]


async def test_the_index_of_a_contract(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket, xperp: PerpMarket
):
  """That of its underlying."""
  row: dict[str, Any] = {'instId': '', 'idxPx': Decimal(100)}
  index = Answers([row])
  monkeypatch.setattr(client.public, 'index_tickers', index)
  assert await swap.index() == 100
  await xperp.index()
  assert [call['inst_id'] for call in index.calls] == ['BTC-USDT', 'BTC-USD']
  row['idxPx'] = ''
  with pytest.raises(MissingData):
    await swap.index()
