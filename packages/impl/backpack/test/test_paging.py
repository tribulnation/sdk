"""Windows and pages of candles, funding and fills."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from typing_extensions import Any, cast

import pytest
from typed_core import PaginatedResponse
from typed_backpack import Backpack

from tribulnation.backpack.core import Shared
from tribulnation.backpack.market.exchanges import BackpackPerpExchange
from tribulnation.backpack.market.markets import BackpackPerpMarket
from tribulnation.sdk.core import AuthError
from tribulnation.sdk.market import ExchangeFundingPayment, ExchangeTrade

T0 = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
SYMBOL = 'SOL_USDC_PERP'


class Paged:
  """A `_paged` method answering the same pages to every call, which records the
  arguments of each and counts the pages fetched."""

  def __init__(self, *pages: list[dict[str, Any]]):
    self.pages = pages
    self.calls = list[tuple[tuple[Any, ...], dict[str, Any]]]()
    self.fetched = 0

  def __call__(self, *args: Any, **kwargs: Any) -> PaginatedResponse[Any, int]:
    """Start one walk."""
    self.calls.append((args, kwargs))

    async def next(state: int) -> tuple[list[dict[str, Any]], int | None]:
      """The page at `state`."""
      self.fetched += 1
      return self.pages[state], state + 1 if state + 1 < len(self.pages) else None

    return PaginatedResponse(0, next)


def shared(**areas: dict[str, Any]) -> Shared:
  """A `Shared` over a fake client with the given methods in each area."""
  client = SimpleNamespace(**{k: SimpleNamespace(**v) for k, v in areas.items()})
  return Shared(client=cast(Backpack, client))


def kline(time: datetime, *, trades: int = 1) -> dict[str, Any]:
  """A candle; without trades Backpack sends it flat."""
  return {
    'start': time,
    'open': Decimal(1),
    'high': Decimal(4),
    'low': Decimal(1),
    'close': Decimal(3),
    'volume': Decimal(5),
    'quoteVolume': Decimal(10),
    'trades': trades,
  }


def fill(time: datetime, symbol: str = SYMBOL, **overrides: Any) -> dict[str, Any]:
  """A taker sell."""
  row: dict[str, Any] = {
    'tradeId': 9,
    'orderId': '5',
    'clientId': '7',
    'symbol': symbol,
    'side': 'Ask',
    'price': Decimal(100),
    'quantity': Decimal(3),
    'fee': Decimal('0.1'),
    'feeSymbol': 'USDC',
    'isMaker': False,
    'timestamp': time,
  }
  return row | overrides


def paid(time: datetime, symbol: str = SYMBOL) -> dict[str, Any]:
  """A funding payment of 2 USDC paid."""
  return {'symbol': symbol, 'quantity': Decimal(-2), 'intervalEndTimestamp': time}


async def test_candles():
  """Periods without trades are left out, and the request covers whole candles, which
  Backpack would otherwise round to the nearest."""
  klines = AsyncMock(
    return_value=[kline(T0), kline(T0 + HOUR), kline(T0 + 2 * HOUR, trades=0)]
  )
  market = BackpackPerpMarket(shared=shared(markets={'klines': klines}), symbol=SYMBOL)
  end = T0 + 2 * HOUR + timedelta(microseconds=1)
  [candle] = await market.candles('1h', T0 + timedelta(minutes=50), end)
  klines.assert_awaited_once_with(
    SYMBOL, interval='1h', start_time=T0, end_time=T0 + 3 * HOUR
  )
  assert (candle.time, candle.open, candle.high) == (T0 + HOUR, 1, 4)
  assert (candle.volume, candle.quote_volume, candle.trades) == (5, 10, 1)


async def test_candles_never_ask_for_more_than_backpack_serves():
  """It refuses a range over 2000 candles, however the bounds fall on the grid."""
  klines = AsyncMock(return_value=[])
  market = BackpackPerpMarket(shared=shared(markets={'klines': klines}), symbol=SYMBOL)
  start = T0 + timedelta(minutes=1)
  assert await market.candles('1h', start, start + 4500 * HOUR) == []
  ranges = [
    (c.kwargs['start_time'], c.kwargs['end_time']) for c in klines.await_args_list
  ]
  assert [(b - a) / HOUR for a, b in ranges] == [2000, 2000, 501]
  assert ranges[0][0] == T0 and ranges[1][0] == ranges[0][1]


async def test_funding_rates():
  """Newest first, stopping at `start`. The running interval's estimate is left out."""
  now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
  rates: list[dict[str, Any]] = [
    {'fundingRate': Decimal(i), 'intervalEndTimestamp': now + (1 - i) * HOUR}
    for i in range(6)
  ]
  history = Paged(rates[:3], rates[2:5], rates[5:])
  market = BackpackPerpMarket(
    shared=shared(futures={'funding_interval_rates_paged': history}), symbol=SYMBOL
  )
  assert [r.rate for r in await market.funding_rates()] == [1, 2, 3, 4, 5]
  history.fetched = 0
  found = await market.funding_rates(now - 2.5 * HOUR, now - HOUR)
  assert [(r.rate, r.time) for r in found] == [(2, now - HOUR), (3, now - 2 * HOUR)]
  assert history.fetched == 2


async def test_funding_payments():
  """Backpack has no time filter: the walk goes oldest first and stops after `end`."""
  payments = Paged(
    [paid(T0 - HOUR), paid(T0)], [paid(T0 + HOUR), paid(T0 + 2 * HOUR)], [paid(T0)]
  )
  ctx = shared(position={'funding_payments_paged': payments})
  market = BackpackPerpMarket(shared=ctx, symbol=SYMBOL)
  found = await market.funding_payments(T0, T0 + HOUR)
  assert [(p.amount, p.time) for p in found] == [(-2, T0), (-2, T0 + HOUR)]
  assert payments.fetched == 2
  assert payments.calls == [((SYMBOL,), {'limit': 1000, 'sort_direction': 'Asc'})]
  every = await BackpackPerpExchange(shared=ctx).funding_payments(None, T0, T0)
  assert [type(p) for p in every] == [ExchangeFundingPayment]
  assert every[0].market_id == SYMBOL


async def test_trades_history():
  """Signed fills with their own fee asset, inclusive bounds, oldest first."""
  fills = Paged(
    [fill(T0), fill(T0, side='Bid', isMaker=True, tradeId=None, clientId=None)],
    [fill(T0 + HOUR), fill(T0 + HOUR + timedelta(microseconds=1))],
  )
  ctx = shared(order={'fills_paged': fills})
  market = BackpackPerpMarket(shared=ctx, symbol=SYMBOL)
  sell, buy, last = await market.trades_history(T0, T0 + HOUR)
  assert (sell.id, sell.order_id, sell.client_order_id) == ('9', '5', '7')
  assert (sell.qty, sell.price, sell.maker) == (-3, 100, False)
  assert sell.fee is not None
  assert (sell.fee.amount, sell.fee.asset) == (Decimal('0.1'), 'USDC')
  assert (buy.id, buy.client_order_id, buy.qty, buy.maker) == (None, None, 3, True)
  assert last.time == T0 + HOUR
  [(_, sent)] = fills.calls
  assert (sent['symbol'], sent['market_type']) == (SYMBOL, ['PERP'])
  assert sent['from_'] == T0 and sent['to'] > T0 + HOUR


async def test_exchange_wide_trades():
  """Every market's, each fill naming its own."""
  fills = Paged([fill(T0), fill(T0, 'BTC_USDC_PERP')])
  exchange = BackpackPerpExchange(shared=shared(order={'fills_paged': fills}))
  found = await exchange.trades_history(None, T0, T0)
  assert [type(t) for t in found] == [ExchangeTrade, ExchangeTrade]
  assert [t.market_id for t in found] == [SYMBOL, 'BTC_USDC_PERP']
  assert fills.calls[0][1]['symbol'] is None


async def test_account_reads_without_a_secret():
  """A public venue raises before anything is sent."""
  ctx = Shared.new()
  market = BackpackPerpMarket(shared=ctx, symbol=SYMBOL)
  with pytest.raises(AuthError):
    await market.trades_history(T0, T0)
  with pytest.raises(AuthError):
    await market.perp_position()
