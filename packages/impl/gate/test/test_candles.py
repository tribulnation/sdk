"""Candles."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_gate import Gate
from tribulnation.sdk.market import PerpMarket, SpotMarket

from .fakes import Answers

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


def spot_row(time: datetime) -> tuple[Any, ...]:
  """A candle of 2 BTC, in Gate's order."""
  numbers = [Decimal(n) for n in (22, 11, 12, 9, 10, 2)]
  return (time, *numbers, True)


def perp_row(time: datetime) -> dict[str, Any]:
  """A candle of 200 contracts."""
  prices = {'o': Decimal(10), 'h': Decimal(12), 'l': Decimal(9), 'c': Decimal(11)}
  return {'t': time, **prices, 'v': Decimal(200), 'sum': Decimal(22)}


def between(from_: datetime, to: datetime) -> list[datetime]:
  """The minutes that Gate answers with: both bounds, in whole seconds, and the one that
  `from_` is in."""
  from_, to = from_.replace(microsecond=0), to.replace(microsecond=0)
  start = from_.replace(second=0)
  return [start + i * MINUTE for i in range((to - start) // MINUTE + 1)]


def spot_rows(*_: Any, from_: datetime, to: datetime, **__: Any) -> list[Any]:
  """Gate's answer for a pair."""
  return [spot_row(time) for time in between(from_, to)]


def perp_rows(*_: Any, from_: datetime, to: datetime, **__: Any) -> list[Any]:
  """Gate's answer for a contract, which can lack the candle that opens at `to`."""
  to = to.replace(microsecond=0)
  return [perp_row(time) for time in between(from_, to) if time < to]


def sizes(rows: Answers) -> list[int]:
  """How many candles each request was for."""
  return [len(between(call['from_'], call['to'])) for call in rows.calls]


async def test_spot(client: Gate, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket):
  """From `start`, before `end`, oldest first, at most 1000 per request."""
  rows = Answers(spot_rows)
  monkeypatch.setattr(client.spot, 'candlesticks', rows)
  candles = await spot.candles('1m', NOW, NOW + 1500 * MINUTE)
  assert [c.time for c in candles] == [NOW + i * MINUTE for i in range(1500)]
  candle = candles[0]
  assert (candle.open, candle.high, candle.low, candle.close) == (10, 12, 9, 11)
  assert (candle.volume, candle.quote_volume) == (2, 22)
  assert sizes(rows) == [1000, 502]
  assert (rows.calls[0]['args'], rows.calls[0]['interval']) == (('BTC_USDT',), '1m')


async def test_perp(client: Gate, monkeypatch: pytest.MonkeyPatch, perp: PerpMarket):
  """The volume is in BTC, and a request has at most 2000."""
  rows = Answers(perp_rows)
  monkeypatch.setattr(client.futures, 'candlesticks', rows)
  candles = await perp.candles('1m', NOW, NOW + 2500 * MINUTE)
  assert [c.time for c in candles] == [NOW + i * MINUTE for i in range(2500)]
  candle = candles[0]
  assert (candle.open, candle.high, candle.low, candle.close) == (10, 12, 9, 11)
  assert (candle.volume, candle.quote_volume) == (2, 22)
  assert sizes(rows) == [2000, 502]
  call = rows.calls[0]
  assert (call['args'], call['settle'], call['interval']) == (
    ('BTC_USDT',),
    'usdt',
    '1m',
  )


async def test_a_start_inside_a_candle(
  client: Gate, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket
):
  """Gate adds the candle that `start` is in, which opened before it."""
  rows = Answers(spot_rows)
  monkeypatch.setattr(client.spot, 'candlesticks', rows)
  candles = await spot.candles('1m', NOW + MINUTE / 2, NOW + 3 * MINUTE)
  assert [c.time for c in candles] == [NOW + MINUTE, NOW + 2 * MINUTE]


@pytest.mark.parametrize('before', [timedelta(0), MINUTE])
async def test_an_end_just_after_an_opening(
  client: Gate, monkeypatch: pytest.MonkeyPatch, perp: PerpMarket, before: timedelta
):
  """The candle that has just opened is there, even alone."""
  monkeypatch.setattr(client.futures, 'candlesticks', Answers(perp_rows))
  candles = await perp.candles('1m', NOW - before, NOW + timedelta(milliseconds=500))
  assert candles[-1].time == NOW
  assert len(candles) == 1 + before // MINUTE


async def test_the_future_is_not_asked(
  client: Gate, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket
):
  """Gate refuses a range that is all in it."""
  rows = Answers([])
  monkeypatch.setattr(client.spot, 'candlesticks', rows)
  now = datetime.now(timezone.utc)
  assert (
    await spot.candles('1h', now + timedelta(days=1), now + timedelta(days=99)) == []
  )
  assert await spot.candles('1h', now, now) == []
  assert rows.calls == []
  await spot.candles('1h', now - timedelta(days=1), now + timedelta(days=99))
  assert len(rows.calls) == 1
