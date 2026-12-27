"""Windows and pages of candles, funding and fills."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from typing_extensions import Any, cast

import pytest
from typed_core import PaginatedResponse
from typed_pacifica import Pacifica

from tribulnation.pacifica.core import Shared
from tribulnation.pacifica.market.exchanges import (
  PacificaPerpExchange,
  PacificaSpotExchange,
)
from tribulnation.pacifica.market.markets import PacificaPerpMarket, PacificaSpotMarket
from tribulnation.sdk.market import ExchangeFundingPayment, ExchangeTrade

T0 = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
HOUR, DAY = timedelta(hours=1), timedelta(days=1)
MILLISECOND = timedelta(milliseconds=1)
MICROSECOND = timedelta(microseconds=1)


class Paged:
  """A `_paged` method answering the same pages to every call, which records the
  arguments of each and counts the pages fetched."""

  def __init__(self, *pages: list[dict[str, Any]]):
    self.pages = pages
    self.calls = list[dict[str, Any]]()
    self.fetched = 0

  def __call__(self, **kwargs: Any) -> PaginatedResponse[Any, int]:
    """Start one walk."""
    self.calls.append(kwargs)

    async def next(state: int) -> tuple[list[dict[str, Any]], int | None]:
      """The page at `state`."""
      self.fetched += 1
      return self.pages[state], state + 1 if state + 1 < len(self.pages) else None

    return PaginatedResponse(0, next)


def shared(*, markets: dict[str, Any] = {}, account: dict[str, Any] = {}) -> Shared:
  """A `Shared` over a fake client with the given methods, listing BTC and one spot
  market."""
  listed = [
    {'symbol': 'BTC', 'instrument_type': 'perpetual', 'base_asset': 'BTC'},
    {'symbol': 'SOL-USDC', 'instrument_type': 'spot', 'base_asset': 'SOL'},
  ]
  client = SimpleNamespace(
    markets=SimpleNamespace(info=AsyncMock(return_value=listed), **markets),
    account=SimpleNamespace(**account),
  )
  return Shared(client=cast(Pacifica, client), address='addr')


def rate(time: datetime, *, paid: str, before: str = '9') -> dict[str, Any]:
  """A funding record: the rate paid at `time`, beside the previous hour's."""
  return {
    'created_at': time,
    'next_funding_rate': Decimal(paid),
    'funding_rate': Decimal(before),
  }


def payment(time: datetime, symbol: str = 'BTC') -> dict[str, Any]:
  """A funding payment of 2 USDC paid."""
  return {'created_at': time, 'symbol': symbol, 'payout': Decimal(-2)}


def trade(time: datetime, symbol: str = 'BTC', **overrides: Any) -> dict[str, Any]:
  """A taker fill that opens a short."""
  row: dict[str, Any] = {
    'history_id': 9,
    'order_id': None,
    'client_order_id': None,
    'symbol': symbol,
    'amount': Decimal(3),
    'price': Decimal(100),
    'entry_price': Decimal(90),
    'fee': Decimal('0.1'),
    'spot_fee': None,
    'event_type': 'fulfill_taker',
    'side': 'open_short',
    'created_at': time,
  }
  return row | overrides


async def test_candles_split_into_windows_and_halve_volume():
  """Each request covers at most 4000 candles and ends before the next window's first;
  rows outside the window are dropped."""
  calls = list[dict[str, Any]]()

  async def candles(symbol: str, **kwargs: Any) -> list[dict[str, Any]]:
    """The window's first candle, and one at its excluded end."""
    calls.append(kwargs)
    prices = {k: Decimal(1) for k in 'ohlc'}
    times = (kwargs['start_time'], kwargs['end_time'] + MICROSECOND)
    return [{'t': t, 'v': Decimal(10), 'n': 4, **prices} for t in times]

  market = PacificaPerpMarket(shared=shared(markets={'candles': candles}), symbol='BTC')
  split, end = T0 + timedelta(minutes=4000), T0 + timedelta(minutes=4005)
  rows = await market.candles('1m', T0, end)
  assert [c.time for c in rows] == [T0, split]
  assert rows[0].volume == 5 and rows[0].trades is None
  assert [(c['start_time'], c['end_time']) for c in calls] == [
    (T0, split - MICROSECOND),
    (split, end - MICROSECOND),
  ]
  assert all(c['limit'] == 4000 for c in calls)


async def test_candle_opening_just_before_the_end():
  """An end a microsecond past a candle's open still asks for that candle."""
  candles = AsyncMock(return_value=[])
  market = PacificaPerpMarket(shared=shared(markets={'candles': candles}), symbol='BTC')
  await market.candles('1m', T0, T0 + MICROSECOND)
  assert candles.call_args.kwargs['end_time'] >= T0


async def test_funding_rates_are_the_rates_paid():
  """The rate paid at a record's time is its `next_funding_rate`; the walk stops at the
  first page reaching past `start`."""
  history = Paged(
    [rate(T0, paid='1'), rate(T0 - HOUR, paid='2')],
    [rate(T0 - 2 * HOUR, paid='3'), rate(T0 - 3 * HOUR, paid='4')],
    [rate(T0 - 4 * HOUR, paid='5')],
  )
  market = PacificaPerpMarket(
    shared=shared(markets={'historical_funding_paged': history}), symbol='BTC'
  )
  rows = await market.funding_rates(T0 - 2 * HOUR, T0 - HOUR)
  assert [(r.rate, r.time) for r in rows] == [(2, T0 - HOUR), (3, T0 - 2 * HOUR)]
  assert history.fetched == 2
  assert len(await market.funding_rates()) == 5


async def test_funding_payments_filter_locally():
  """The account's payments are filtered to the market and window, received-positive,
  and the walk stops past `start`."""
  history = Paged(
    [payment(T0), payment(T0 - HOUR, 'ETH')],
    [payment(T0 - HOUR), payment(T0 - DAY)],
    [payment(T0 - 2 * DAY)],
  )
  ctx = shared(account={'funding_history_paged': history})
  start = T0 - 2 * HOUR
  rows = await PacificaPerpMarket(shared=ctx, symbol='BTC').funding_payments(start, T0)
  assert [(r.amount, r.time) for r in rows] == [(-2, T0), (-2, T0 - HOUR)]
  assert history.fetched == 2
  every = await PacificaPerpExchange(shared=ctx).funding_payments(None, start, T0)
  assert [r.market_id for r in every] == ['BTC', 'ETH', 'BTC']
  assert all(isinstance(r, ExchangeFundingPayment) for r in every)


async def test_fills_walk_30_day_windows():
  """Adjacent windows of at most 30 days, newest first. Pacifica leaves out fills at
  `end_time`, so the first window ends a millisecond late to include `end`."""
  history = Paged([trade(T0 + MILLISECOND), trade(T0)])
  ctx = shared(account={'trade_history_paged': history})
  start = T0 - 45 * DAY
  market = PacificaPerpMarket(shared=ctx, symbol='BTC')
  fill, *_ = await market.trades_history(start, T0)
  assert fill.time == T0
  assert (fill.qty, fill.price, fill.order_id) == (-3, 100, None) and not fill.maker
  assert fill.fee is not None and fill.fee.amount == Decimal('0.1')
  upper = T0 + MILLISECOND
  lower = upper - 30 * DAY
  assert [(c['start_time'], c['end_time']) for c in history.calls] == [
    (lower, upper),
    (start, lower),
  ]
  assert all(c['symbol'] == 'BTC' for c in history.calls)


async def test_exchange_fills_are_of_its_own_markets():
  """Every market in one walk, spot fills apart; a delisted market is a perpetual."""
  history = Paged([trade(T0), trade(T0, 'SOL-USDC'), trade(T0, 'GONE')])
  exchange = PacificaPerpExchange(
    shared=shared(account={'trade_history_paged': history})
  )
  rows = await exchange.trades_history(None, T0 - DAY, T0)
  assert [r.market_id for r in rows] == ['BTC', 'GONE']
  assert all(isinstance(r, ExchangeTrade) for r in rows)
  assert history.calls[0]['symbol'] is None
  spot = await PacificaSpotExchange(shared=exchange.shared).trades_history(
    None, T0 - DAY, T0
  )
  assert [r.market_id for r in spot] == ['SOL-USDC']
  with pytest.raises(ValueError):
    await PacificaSpotExchange(shared=exchange.shared).trades_history('BTC', T0, T0)
  with pytest.raises(ValueError):
    await exchange.trades_history('SOL-USDC', T0, T0)


async def test_spot_fills_pay_their_fee_in_the_asset_received():
  """A buy's fee is in SOL, a sell's in USDC, of one market or every market."""
  buy = trade(T0, 'SOL-USDC', side='open_long', spot_fee=Decimal('0.001'))
  ctx = shared(
    account={'trade_history_paged': Paged([buy, trade(T0, 'SOL-USDC')], [buy])}
  )
  rows = await PacificaSpotMarket(shared=ctx, symbol='SOL-USDC').trades_history(T0, T0)
  fees = [(r.qty, r.fee.amount, r.fee.asset) for r in rows if r.fee is not None]
  bought, sold = (3, Decimal('0.001'), 'SOL'), (-3, Decimal('0.1'), 'USDC')
  assert fees == [bought, sold, bought]
  every = await PacificaSpotExchange(shared=ctx).trades_history(None, T0, T0)
  assert [r.fee for r in every] == [r.fee for r in rows]
