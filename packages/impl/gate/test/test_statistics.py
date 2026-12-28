"""Tickers, statistics and funding."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_core.util.paging import PaginatedResponse
from typed_gate import Gate
from tribulnation.sdk.market import PerpMarket
from tribulnation.gate import GateMarket

from .fakes import Answers

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


async def test_spot_tickers(
  client: Gate, monkeypatch: pytest.MonkeyPatch, venue: GateMarket
):
  """A price that does not exist, which Gate sends as '' or 0, is none."""
  volumes = {'base_volume': Decimal(2), 'quote_volume': Decimal(20)}
  prices = {'last': Decimal(10), 'highest_bid': Decimal(9), 'lowest_ask': Decimal(11)}
  empty: dict[str, Any] = {'last': Decimal(0), 'highest_bid': '', 'lowest_ask': ''}
  rows = Answers(
    [
      {'currency_pair': 'BTC_USDT', **prices, **volumes},
      {'currency_pair': 'NEW_USDT', **empty, **volumes},
    ]
  )
  monkeypatch.setattr(client.spot, 'tickers', rows)
  exchange = await venue.spot_exchange('spot')
  tickers = await exchange.tickers()
  btc, new = tickers['BTC_USDT'], tickers['NEW_USDT']
  assert (btc.last, btc.bid, btc.ask, btc.bid_qty) == (10, 9, 11, None)
  assert (btc.base_volume_24h, btc.quote_volume_24h) == (2, 20)
  assert (new.last, new.bid, new.ask) == (None, None, None)
  assert set(await exchange.tickers(['NEW_USDT', 'NOPE'])) == {'NEW_USDT'}
  assert await exchange.tickers([]) == {}
  assert len(rows.calls) == 2


async def test_perp_tickers(
  client: Gate, monkeypatch: pytest.MonkeyPatch, venue: GateMarket
):
  """In BTC, not in contracts. A side without a price has no size."""
  row: dict[str, Any] = {
    'contract': 'BTC_USDT',
    'quanto_multiplier': Decimal('0.01'),
    'last': Decimal(10),
    'highest_bid': Decimal(9),
    'highest_size': Decimal(200),
    'lowest_ask': Decimal(0),
    'lowest_size': Decimal(0),
    'volume_24h': Decimal(500),
    'volume_24h_quote': Decimal(50),
  }
  rows = Answers([row])
  monkeypatch.setattr(client.futures, 'tickers', rows)
  exchange = await venue.perp_exchange('perp')
  ticker = (await exchange.tickers())['BTC_USDT']
  assert (ticker.last, ticker.bid, ticker.bid_qty) == (10, 9, 2)
  assert (ticker.ask, ticker.ask_qty) == (None, None)
  assert (ticker.base_volume_24h, ticker.quote_volume_24h) == (5, 50)
  assert await exchange.tickers(['NOPE']) == {}
  assert rows.calls[0] == {'args': ('usdt',)}


async def test_statistics(venue: GateMarket, contracts: Answers):
  """One request, never an old one unless the caller allows it."""
  exchange = await venue.perp_exchange('perp')
  await exchange.markets()
  stats = (await exchange.perp_stats())['BTC_USDT']
  assert (stats.index, stats.mark, stats.funding) == (100, 101, Decimal('0.0001'))
  assert (stats.next_funding_time, stats.funding_interval) == (NOW + 8 * HOUR, 8 * HOUR)
  assert stats.open_interest == 5
  assert len(contracts.calls) == 2
  await exchange.perp_stats(ttl=timedelta(minutes=1))
  assert await exchange.perp_stats([]) == await exchange.perp_stats(
    ['NOPE'], ttl=timedelta(minutes=1)
  )
  assert len(contracts.calls) == 2


async def test_the_next_settlement(
  client: Gate,
  monkeypatch: pytest.MonkeyPatch,
  perp: PerpMarket,
  contract: dict[str, Any],
):
  """And the index, from the contract alone."""
  rows = Answers(contract)
  monkeypatch.setattr(client.futures, 'contract', rows)
  funding = await perp.next_funding()
  assert (funding.rate, funding.time) == (Decimal('0.0001'), NOW + 8 * HOUR)
  assert funding.interval == 8 * HOUR
  assert await perp.index() == 100
  assert rows.calls[0] == {'args': (), 'contract': 'BTC_USDT', 'settle': 'usdt'}


async def test_past_rates(
  client: Gate, monkeypatch: pytest.MonkeyPatch, perp: PerpMarket
):
  """Both bounds are inclusive, and nothing older than `start` is asked for."""
  times = [NOW - 8 * i * HOUR for i in range(5)]
  asked: list[int] = []

  def paged(contract: str, *, settle: str, to: datetime | None) -> Any:
    """Pages of two rates before `to`, recording which are asked for."""
    assert (contract, settle) == ('BTC_USDT', 'usdt')
    before = [time for time in times if to is None or time < to]
    pages = [before[i : i + 2] for i in range(0, len(before), 2)]

    async def fetch(page: int) -> Any:
      """One page and the next one's number."""
      asked.append(page)
      rows: list[Any] = [{'t': time, 'r': Decimal(time.hour)} for time in pages[page]]
      return rows, page + 1 if page + 1 < len(pages) else None

    return PaginatedResponse(0, fetch)

  monkeypatch.setattr(client.futures, 'funding_rate_history_paged', paged)
  rates = await perp.funding_rates(NOW - 16 * HOUR, NOW)
  assert [(r.time, r.rate) for r in rates] == [(time, time.hour) for time in times[:3]]
  assert asked == [0, 1]
  assert len(await perp.funding_rates()) == 5
  with pytest.raises(ValueError):
    perp.funding_rates(datetime(2026, 1, 1))
