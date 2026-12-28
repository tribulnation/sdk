"""The account's fills, live and past, and its orders."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import asyncio

import pytest
from typing_extensions import Any
from typed_core import exceptions as typed
from typed_okx import OKX
from typed_okx.core.envelope import error
from tribulnation.sdk.core import BadRequest, ValidationError
from tribulnation.sdk.market import Market, PerpMarket, SpotMarket, Trade
from tribulnation.okx import OkxMarket

from .trading_fakes import Answers, Channel

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def event(trade_id: str, **fields: Any) -> dict[str, Any]:
  """An order event of the swap with a fill of 2 contracts, or without a `trade_id`."""
  return {
    'instId': 'BTC-USDT-SWAP',
    'tradeId': trade_id,
    'ordId': '11',
    'clOrdId': 'mine',
    'side': 'sell',
    'fillPx': Decimal(50000) if trade_id else '',
    'fillSz': Decimal(2) if trade_id else Decimal(0),
    'fillTime': NOW if trade_id else '',
    'execType': 'T',
    'fillFee': Decimal('-0.5'),
    'fillFeeCcy': 'USDT',
    'fee': Decimal('-9'),
    'feeCcy': 'USDT',
    **fields,
  }


def message(*events: dict[str, Any]) -> dict[str, Any]:
  """A message of the order channel."""
  return {'arg': {'channel': 'orders'}, 'data': list(events)}


async def read(market: Market, count: int) -> list[Trade]:
  """The next fills of a new reader."""
  trades: list[Trade] = []
  async with asyncio.timeout(2):
    async with market.trades_stream() as stream:
      async for trade in stream:
        trades.append(trade)
        if len(trades) == count:
          break
  return trades


async def test_only_new_fills_are_sent(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket
):
  """Placing, cancelling and a repeated message are not fills. A liquidation has a
  negative trade ID."""
  channel = Channel(
    [
      [
        message(event('')),
        message(event('1')),
        message(event('1'), event('-7', side='buy', execType='M', clOrdId='')),
        message(event('1', instId='BTC-USDC')),
        message(event(''), event('2', fillFee=Decimal('0.1'))),
      ]
    ]
  )
  monkeypatch.setattr(client.streams.trade, 'orders', channel)
  first, second, third = await read(swap, 3)
  assert (first.id, first.order_id, first.client_order_id) == ('1', '11', 'mine')
  assert (first.qty, first.price, first.maker) == (Decimal('-0.02'), 50000, False)
  assert first.fee == Trade.Fee(amount=Decimal('0.5'), asset='USDT')
  assert (second.id, second.qty, second.maker) == ('-7', Decimal('0.02'), True)
  assert second.client_order_id is None
  assert third.id == '2'
  assert third.fee == Trade.Fee(amount=Decimal('-0.1'), asset='USDT')
  assert channel.subscribed == [('ANY',)]


async def test_markets_share_the_order_channel(
  client: OKX, monkeypatch: pytest.MonkeyPatch, spot: SpotMarket, swap: PerpMarket
):
  """Each gets its own fills, and an unreadable message ends the stream of all."""
  both = message(event('1'), event('1', instId='BTC-USDC'))
  broken = typed.ValidationError('unreadable')
  channel = Channel([[both], [both, broken], [both]])
  monkeypatch.setattr(client.streams.trade, 'orders', channel)
  [of_pair], [of_swap] = await asyncio.gather(read(spot, 1), read(swap, 1))
  assert (of_pair.qty, of_swap.qty) == (Decimal(-2), Decimal('-0.02'))
  assert len(channel.subscribed) == 1
  results = await asyncio.gather(read(spot, 9), read(swap, 9), return_exceptions=True)
  assert [type(r) for r in results] == [ValidationError, ValidationError]
  assert len(await read(swap, 1)) == 1


def fill(bill: str, time: datetime, **fields: Any) -> dict[str, Any]:
  """A fill of 2 contracts of the swap."""
  return {
    'instId': 'BTC-USDT-SWAP',
    'billId': bill,
    'tradeId': f't{bill}',
    'ordId': '11',
    'clOrdId': '',
    'side': 'buy',
    'fillPx': Decimal(50000),
    'fillSz': Decimal(2),
    'fillTime': time,
    'ts': time,
    'execType': 'M',
    'fee': Decimal('0.2'),
    'feeCcy': 'USDT',
    **fields,
  }


async def test_history_is_split_at_two_days(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket
):
  """Recent fills from one endpoint and older ones from the other, none twice. OKX selects
  by the time of the record, so it is asked for a minute more than is given back."""
  recent = [fill('4', NOW + timedelta(seconds=1)), fill('3', NOW), fill('2', NOW)]
  old = [fill('2', NOW), fill('1', NOW - timedelta(days=5))]
  fills, history = Answers(recent), Answers(old)
  monkeypatch.setattr(client.trade, 'fills', fills)
  monkeypatch.setattr(client.trade, 'fills_history', history)
  start = NOW - timedelta(days=5)
  trades = await swap.trades_history(start, NOW)
  assert [t.id for t in trades] == ['t3', 't2', 't1']
  assert trades[0].qty == Decimal('0.02') and trades[0].maker
  assert trades[0].fee == Trade.Fee(amount=Decimal('-0.2'), asset='USDT')
  [new], [older] = fills.calls, history.calls
  assert new['args'] == older['args'] == ('SWAP',)
  assert new['inst_id'] == older['inst_id'] == 'BTC-USDT-SWAP'
  assert older['begin'] == start and older['end'] == new['begin']
  split = datetime.now(timezone.utc) - timedelta(days=2)  # `NOW` is as old as the test run
  assert abs(split - new['begin']) < timedelta(minutes=1)
  assert new['end'] == NOW + timedelta(minutes=1)


async def test_history_asks_only_what_it_needs(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket
):
  """One endpoint when the window is on one side of the split."""
  fills, history = Answers([]), Answers([])
  monkeypatch.setattr(client.trade, 'fills', fills)
  monkeypatch.setattr(client.trade, 'fills_history', history)
  assert await swap.trades_history(NOW - timedelta(hours=1), NOW) == []
  assert (len(fills.calls), len(history.calls)) == (1, 0)
  end = NOW - timedelta(days=4)
  assert await swap.trades_history(end - timedelta(days=1), end) == []
  assert (len(fills.calls), len(history.calls)) == (1, 1)
  assert history.calls[0]['end'] == end + timedelta(minutes=1)
  with pytest.raises(ValueError):
    await swap.trades_history(datetime(2026, 1, 1), NOW)


async def test_history_of_an_exchange(
  client: OKX, monkeypatch: pytest.MonkeyPatch, venue: OkxMarket
):
  """Both types in one walk each; a contract that is not listed has no known size."""
  rows = {
    'SWAP': [fill('1', NOW), fill('2', NOW, instId='GONE-USDT-SWAP')],
    'FUTURES': [fill('3', NOW, instId='BTC-USD_UM_XPERP-310404')],
  }

  def answer(kind: str, *, inst_id: str | None, **_: Any) -> list[Any]:
    """Those of one instrument, or of all."""
    return [row for row in rows[kind] if inst_id in (None, row['instId'])]

  fills = Answers(answer)
  monkeypatch.setattr(client.trade, 'fills', fills)
  exchange = await venue.perp_exchange('perp')
  trades = await exchange.trades_history(None, NOW - timedelta(hours=1), NOW)
  assert [(t.market_id, t.qty) for t in trades] == [
    ('BTC-USDT-SWAP', Decimal('0.02')),
    ('BTC-USD_UM_XPERP-310404', Decimal('0.0002')),
  ]
  assert [call['inst_id'] for call in fills.calls] == [None, None]
  one = await exchange.trades_history('BTC-USDT-SWAP', NOW - timedelta(hours=1), NOW)
  assert [t.id for t in one] == ['t1']


async def test_history_of_every_pair(
  client: OKX, monkeypatch: pytest.MonkeyPatch, venue: OkxMarket, trading: Any
):
  """Delisted pairs too: a pair's sizes need no conversion."""
  rows = [fill('2', NOW, instId='BTC-USDC'), fill('1', NOW, instId='GONE-USDC')]
  monkeypatch.setattr(client.trade, 'fills', Answers(rows))
  exchange = await venue.spot_exchange('spot')
  trades = await exchange.trades_history(None, NOW - timedelta(hours=1), NOW)
  assert [(t.market_id, t.qty) for t in trades] == [('BTC-USDC', 2), ('GONE-USDC', 2)]


def order(**fields: Any) -> dict[str, Any]:
  """An order of the swap, 3 contracts of which 1 filled."""
  return {
    'instId': 'BTC-USDT-SWAP',
    'ordId': '11',
    'side': 'sell',
    'px': Decimal(50000),
    'sz': Decimal(3),
    'accFillSz': Decimal(1),
    'state': 'partially_filled',
    'tgtCcy': '',
    **fields,
  }


async def test_the_state_of_an_order(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket, spot: SpotMarket
):
  """Signed, in base units. One that OKX does not have is `None`, and an ID it cannot read
  is an error."""
  rows = [order()]
  monkeypatch.setattr(client.trade, 'order', Answers(rows))
  state = await swap.query_order('11')
  assert state is not None and state.active
  assert (state.qty, state.filled_qty) == (Decimal('-0.03'), Decimal('-0.01'))
  for ended in ('filled', 'canceled', 'mmp_canceled'):
    rows[:] = [order(state=ended)]
    state = await swap.query_order('11')
    assert state is not None and not state.active
  rows[:] = [order(px='', tgtCcy='quote_ccy', sz=Decimal(500), side='buy')]
  state = await spot.query_order('11')
  assert state is not None
  assert (state.price, state.qty, state.filled_qty) == (0, 1, 1)

  def missing(code: str) -> Any:
    """Raises OKX's code."""

    def answer(**_: Any) -> Any:
      raise error(code, 'why')

    return Answers(answer)

  monkeypatch.setattr(client.trade, 'order', missing('51603'))
  assert await swap.query_order('11') is None
  monkeypatch.setattr(client.trade, 'order', missing('51000'))
  with pytest.raises(BadRequest):
    await swap.query_order('x')


async def test_a_confirmed_order_has_its_fill(
  client: OKX, monkeypatch: pytest.MonkeyPatch, swap: PerpMarket, trading: Any
):
  """Once OKX says that it ended, and without a sign."""
  monkeypatch.setattr(client.trade, 'order', Answers([order(state='canceled')]))
  response = await swap.place_order(
    {'type': 'MARKET', 'qty': '-0.03', 'price': 50000}, confirm=timedelta(seconds=1)
  )
  assert response.filled_qty == Decimal('0.01')
