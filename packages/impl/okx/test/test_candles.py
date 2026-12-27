"""Candles."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from typing_extensions import Any
from typed_okx import OKX
from tribulnation.sdk.market import PerpMarket, SpotMarket

from .trading_fakes import Answers

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


def row(time: datetime) -> tuple[Any, ...]:
  """A candle of 200 contracts."""
  prices = [Decimal(p) for p in (10, 12, 9, 11)]
  return (time, *prices, Decimal(200), Decimal(2), Decimal(22), '1')


async def test_a_window(client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket):
  """From `start`, before `end`, with the volume in base units."""
  history = Answers([row(NOW + i * MINUTE) for i in (3, 2, 1, 0, -1)])
  monkeypatch.setattr(client.market, 'candles_history', history)
  candles = await swap.candles('1m', NOW, NOW + 3 * MINUTE)
  assert [c.time for c in candles] == [NOW + i * MINUTE for i in (2, 1, 0)]
  candle = candles[0]
  assert (candle.open, candle.high, candle.low, candle.close) == (10, 12, 9, 11)
  assert (candle.volume, candle.quote_volume, candle.trades) == (2, 22, None)
  [call] = history.calls
  assert (call['args'], call['bar'], call['limit']) == (('BTC-USDT-SWAP',), '1m', 300)
  assert call['before'] == NOW - timedelta(milliseconds=1)


async def test_every_page(
  client: OKX, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket
):
  """A full page of 300 is followed by the next one."""

  def page(*_: Any, after: datetime, before: datetime, **__: Any) -> list[Any]:
    """The 300 candles before `after`."""
    times = [NOW + i * MINUTE for i in range(400, -1, -1)]
    return [row(t) for t in times if before < t < after][:300]

  history = Answers(page)
  monkeypatch.setattr(client.market, 'candles_history', history)
  candles = await spot.candles('1m', NOW, NOW + 400 * MINUTE)
  assert [c.time for c in candles] == [NOW + i * MINUTE for i in range(399, -1, -1)]
  assert len(history.calls) == 2


async def test_intervals(
  client: OKX, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket
):
  """A day opens at 00:00 UTC, not at OKX's own hour."""
  history = Answers([])
  monkeypatch.setattr(client.market, 'candles_history', history)
  assert spot.CANDLE_INTERVALS == {'1m', '5m', '15m', '1h', '4h', '1d'}
  for interval in ('1m', '5m', '15m', '1h', '4h', '1d'):
    await spot.candles(interval, NOW, NOW + MINUTE)
  bars = [call['bar'] for call in history.calls]
  assert bars == ['1m', '5m', '15m', '1H', '4H', '1Dutc']
  history.calls.clear()
  assert await spot.candles('1m', NOW, NOW) == []
  assert history.calls == []
