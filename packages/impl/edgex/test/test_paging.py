"""Candles and funding rates: requests, bounds and page retries."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from typing_extensions import Any

import pytest

from tribulnation.edgex.market.exchanges import EdgexPerpExchange
from tribulnation.sdk import Context
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.market import CandleInterval

from .conftest import SAMPLES, FakeEdgex, millis, paged

HOUR = timedelta(hours=1)
END = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)


def candle(open_time: datetime) -> dict[str, Any]:
  """An hourly candle."""
  return {**SAMPLES['kline'], 'klineTime': millis(open_time)}


def rate(time: datetime) -> dict[str, Any]:
  """A funding settlement."""
  return {**SAMPLES['funding_rate'], 'fundingTime': millis(time)}


async def test_candles(edgex: FakeEdgex, exchange: EdgexPerpExchange):
  """Every page is read, a failed one again, empty ones included; a candle carries base
  and USDC volume."""
  first, second = [candle(END - HOUR), candle(END - 2 * HOUR)], [candle(END - 3 * HOUR)]
  paged(edgex, 'getKline', [first, [], second])
  await exchange.markets()
  edgex.statuses = [500]
  with Context().retried(ApiError, max_retries=1, base_delay=0).use():
    rows = await exchange.candles('BTCUSDC', '1h', END - 3 * HOUR, END)
  assert [c.time for c in rows] == [END - HOUR, END - 2 * HOUR, END - 3 * HOUR]
  c = rows[0]
  assert (c.open, c.high, c.low, c.close) == (
    D('46526.5'),
    D('46854.3'),
    D('46066.1'),
    D('46615.7'),
  )
  assert (c.volume, c.quote_volume, c.trades) == (
    D('379.942'),
    D('17635257.0210'),
    6908,
  )
  request = {
    'contractId': '30000001',
    'klineType': 'HOUR_1',
    'priceType': 'LAST_PRICE',
    'filterBeginKlineTimeInclusive': millis(END - 3 * HOUR),
    'filterEndKlineTimeExclusive': str(int(millis(END)) + 1),
    'size': '1000',
  }
  assert edgex.asked('getKline') == [
    request,
    request,
    {**request, 'offsetData': '1'},
    {**request, 'offsetData': '2'},
  ]


@pytest.mark.parametrize(
  ('interval', 'kline_type'),
  [
    ('1m', 'MINUTE_1'),
    ('5m', 'MINUTE_5'),
    ('15m', 'MINUTE_15'),
    ('1h', 'HOUR_1'),
    ('4h', 'HOUR_4'),
    ('1d', 'DAY_1'),
  ],
)
async def test_every_interval_is_asked_by_its_name(
  edgex: FakeEdgex,
  exchange: EdgexPerpExchange,
  interval: CandleInterval,
  kline_type: str,
):
  """Another length would come back under the wrong name."""
  paged(edgex, 'getKline', [[]])
  assert await exchange.candles('BTCUSDC', interval, END - HOUR, END) == []
  [query] = edgex.asked('getKline')
  assert query['klineType'] == kline_type


async def test_candle_bounds_are_half_open(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """`start` is in and `end` is out, to the microsecond edgeX cannot express."""
  paged(edgex, 'getKline', [[candle(END - i * HOUR) for i in range(4)]])
  tick = timedelta(microseconds=1)

  async def opens(start: datetime, end: datetime) -> list[datetime]:
    """The open times served."""
    return [c.time for c in await exchange.candles('BTCUSDC', '1h', start, end)]

  assert await opens(END - 2 * HOUR, END) == [END - HOUR, END - 2 * HOUR]
  assert await opens(END - 2 * HOUR + tick, END + tick) == [END, END - HOUR]
  assert await opens(END, END) == []


async def test_candles_check_their_arguments(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """Naive or reversed bounds are refused before any request."""
  market = await exchange.market('BTCUSDC')
  assert market.CANDLE_INTERVALS == {'1m', '5m', '15m', '1h', '4h', '1d'}
  with pytest.raises(ValueError, match='timezone'):
    await market.candles('1h', datetime(2026, 1, 1), END)
  with pytest.raises(ValueError, match='precede'):
    await market.candles('1h', END, END - HOUR)
  assert edgex.asked('getKline') == []


async def test_funding_rates(edgex: FakeEdgex, exchange: EdgexPerpExchange):
  """Settlements only, both bounds included."""
  step = 4 * HOUR
  paged(
    edgex, 'getFundingRatePage', [[rate(END + step), rate(END)], [rate(END - step)]]
  )
  rows = await exchange.funding_rates('BTCUSDC', END - step, END)
  assert [(r.time, r.rate) for r in rows] == [
    (END, D('-0.0000521')),
    (END - step, D('-0.0000521')),
  ]
  assert edgex.asked('getFundingRatePage')[0] == {
    'contractId': '30000001',
    'filterSettlementFundingRate': 'true',
    'filterBeginTimeInclusive': millis(END - step),
    'filterEndTimeExclusive': str(int(millis(END)) + 1),
    'size': '1000',
  }


async def test_funding_rates_without_bounds(
  edgex: FakeEdgex, exchange: EdgexPerpExchange
):
  """No bound means everything edgeX has."""
  paged(edgex, 'getFundingRatePage', [[rate(END)]])
  assert len(await exchange.funding_rates('BTCUSDC')) == 1
  [query] = edgex.asked('getFundingRatePage')
  assert (
    'filterBeginTimeInclusive' not in query and 'filterEndTimeExclusive' not in query
  )
