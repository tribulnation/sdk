"""The trader's fills, past and live, through the public API and the fake venue."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from tribulnation.gtrade.market import history
from tribulnation.sdk.core import ApiError, AuthError, NetworkError
from tribulnation.sdk.market import ExchangeTrade, Trade

from .conftest import Call, Events, Reply, Venue
from .rows import Json, MARKET, Row, TRADER, trade_event, trader_fill, trader_history


HISTORY = f'/api/personal-trading-history/{TRADER}'
DAY = datetime(2026, 11, 9, tzinfo=timezone.utc)
END = DAY + timedelta(days=1)


def row(id: int, action: str, *, size: float | None = None, **changes: Json) -> Row:
  """History row `id`, at `id` minutes into `DAY`, of trade 55 unless `changes` say so;
  `size` is in base units."""
  meta: dict[str, Json] = {}
  if size is not None:
    meta['priceImpact'] = {
      'positionSizeToken': size,
      'fixedSpreadP': 0.005,
      'cumulVolPriceImpactP': 0,
      'skewPriceImpactP': 0,
      'totalPriceImpactP': 0.005,
      'priceAfterImpact': 70000,
    }
  if action.startswith('TradeClosed'):
    meta['closingTradingFeesCollateral'] = 0.3
  elif action == 'TradePosSizeIncrease':
    meta['openingFeesCollateral'] = 0.1
  elif action == 'TradePosSizeDecrease':
    meta['closingFeeCollateral'] = 0.2
  fields: Row = {
    'id': id,
    'date': (DAY + timedelta(minutes=id)).isoformat(),
    'action': action,
    'price': 70000,
    'meta': meta,
    'tx': f'0x{id:064x}',
  }
  return trader_fill(**{**fields, **changes})


def event(of: Row, **changes: Json) -> Row:
  """The event of a history row, with the address in lower case."""
  same: Row = {key: of[key] for key in ('date', 'pair', 'action', 'tx', 'tradeIndex')}
  fields: Row = {**same, 'address': TRADER.lower(), **changes}
  return trade_event(**fields)


def time_of(row: Row) -> datetime:
  """When a history row happened."""
  return datetime.fromisoformat(str(row['date']))


def serve(venue: Venue, rows: list[Row], *, page: int = 1000):
  """Answer the trader's history as the venue does: newest first by date, by the filters
  and in pages, whose cursor is how many rows went before."""

  def reply(call: Call) -> Reply:
    """One page."""
    query = call.query
    start = datetime.fromisoformat(query.get('startDate', '2020-01-01T00:00:00Z'))
    end = datetime.fromisoformat(query['endDate'])
    skip = int(query.get('cursor', 0))
    found = [
      r
      for r in sorted(rows, key=time_of, reverse=True)
      if start <= time_of(r) <= end and query.get('pair', r['pair']) == r['pair']
    ]
    last = skip + page
    return Reply(
      body=trader_history(
        found[skip:last], next_cursor=last if len(found) > last else None
      )
    )

  venue.on('GET', HISTORY, reply)


async def past(venue: Venue, start: datetime = DAY, end: datetime = END) -> list[Trade]:
  """BTC/USD's fills in a window."""
  async with venue.reader() as gtrade:
    return list(await (await gtrade.perp.market(MARKET)).trades_history(start, end))


async def test_a_recorded_open(venue: Venue):
  """Every field of the SDK's trade."""
  serve(venue, [trader_fill()])
  (trade,) = await past(venue)
  assert (trade.id, trade.order_id, trade.maker) == ('3980585', None, False)
  assert trade.price == Decimal('74693.0291748152')
  assert trade.qty == Decimal('0.004133020806331105')
  assert trade.time == datetime(2026, 11, 9, 17, 48, 36, tzinfo=timezone.utc)
  assert trade.fee == Trade.Fee(amount=Decimal('0.108045'), asset='USDC')
  assert (
    trade.details['meta']['uiRealizedPnlData']['realizedFundingFeesCollateral'] == 0
  )
  (request,) = venue.requests('GET', HISTORY)
  assert (request.query['chainId'], request.query['pair']) == ('42161', 'BTC/USD')


@pytest.mark.parametrize(('long', 'sign'), [(1, 1), (0, -1)])
async def test_a_trade_nets_to_zero(venue: Venue, long: int, sign: int):
  """The close trades what is left, whatever its row says; leverage updates and profit
  withdrawals are not fills."""
  rows = [
    row(1, 'TradeOpenedMarket', size=0.5, long=long),
    row(2, 'TradePosSizeIncrease', size=0.25, long=long),
    row(3, 'TradeLeverageUpdate', long=long),
    row(4, 'TradePosSizeDecrease', size=0.125, long=long),
    row(5, 'TradePosPnlRealized', size=0.5, long=long),
    row(6, 'TradeClosedLIQ', long=long),
  ]
  serve(venue, rows, page=2)
  trades = await past(venue)
  assert [trade.id for trade in trades] == ['6', '4', '2', '1']
  assert [trade.qty * sign for trade in trades] == [
    Decimal('-0.625'),
    Decimal('-0.125'),
    Decimal('0.25'),
    Decimal('0.5'),
  ]
  fees = [trade.fee.amount if trade.fee else None for trade in trades]
  assert fees == [Decimal('0.3'), Decimal('0.2'), Decimal('0.1'), None]


async def test_a_triggered_open_is_sized_by_its_notional(venue: Venue):
  """Its row carries no size: 140 USDC at 10x and 70000 is 0.02."""
  opened = row(1, 'TradeOpenedLimit', leverage=10)
  opened['size'] = 140
  serve(venue, [opened, row(2, 'TradeClosedTP')])
  assert [trade.qty for trade in await past(venue)] == [
    Decimal('-0.02'),
    Decimal('0.02'),
  ]


async def test_a_close_reads_back_to_its_opening(venue: Venue):
  """The window has only the close. Other trades before it are not counted, and the row
  at the window's start, which both reads return, counts once."""
  rows = [
    row(1, 'TradeOpenedMarket', size=9, tradeIndex=55),
    row(2, 'TradeClosedMarket', size=9, tradeIndex=55),
    row(3, 'TradeOpenedMarket', size=0.5, tradeIndex=56),
    row(4, 'TradeOpenedMarket', size=7, tradeIndex=57),
    row(5, 'TradePosSizeDecrease', size=0.125, tradeIndex=56),
    row(6, 'TradeClosedSL', tradeIndex=56),
  ]
  serve(venue, rows, page=1)
  trades = await past(venue, start=DAY + timedelta(minutes=5))
  assert [(t.id, t.qty) for t in trades] == [
    ('6', Decimal('-0.375')),
    ('5', Decimal('-0.125')),
  ]
  read = [call.query.get('cursor') for call in venue.requests('GET', HISTORY)]
  assert read == [None, '1', None, '1', '2'], 'it stops at the opening'


async def test_ids_do_not_follow_time(venue: Venue):
  """An older fill can have a larger id: it is in the size of the close all the same."""
  rows = [
    row(1, 'TradeOpenedMarket', size=0.5),
    row(5000, 'TradePosSizeIncrease', size=0.25, date='2026-11-09T00:02:00Z'),
    row(300, 'TradeClosedLIQ', date='2026-11-09T00:03:00Z'),
  ]
  serve(venue, rows)
  (close,) = await past(venue, start=DAY + timedelta(minutes=3))
  assert close.qty == Decimal('-0.75')


@pytest.mark.parametrize(
  ('rows', 'reason'),
  [
    ([row(1, 'TradeClosedSL')], 'lacks the opening'),
    ([row(1, 'TradePosSizeDecrease')], 'no size'),
  ],
)
async def test_an_unknown_size_raises(venue: Venue, rows: list[Row], reason: str):
  """Never a guess."""
  serve(venue, rows)
  with pytest.raises(ApiError, match=reason):
    await past(venue)


async def test_every_market_at_once(venue: Venue):
  """Without other collaterals or quotes."""
  rows = [
    row(1, 'TradeOpenedMarket', size=0.5),
    row(2, 'TradeOpenedMarket', size=2, tradeIndex=56, pair='ETH/USD'),
    row(3, 'TradeOpenedMarket', size=3, tradeIndex=57, collateralIndex=2),
    row(4, 'TradeOpenedMarket', size=4, tradeIndex=58, pair='USD/JPY'),
  ]
  serve(venue, rows)
  async with venue.reader() as gtrade:
    trades = await gtrade.perp.trades_history(None, DAY, END)
  assert all(isinstance(trade, ExchangeTrade) for trade in trades)
  assert [(trade.market_id, trade.qty) for trade in trades] == [
    ('arbitrum-usdc:ETH/USD', 2),
    (MARKET, Decimal('0.5')),
  ]


async def test_history_needs_the_address(venue: Venue):
  """It is public, but of one trader."""
  async with venue.public() as gtrade:
    with pytest.raises(AuthError, match='address'):
      await gtrade.perp.trades_history(None, DAY, END)
    btc = await gtrade.perp.market(MARKET)
    with pytest.raises(AuthError, match='address'):
      async with btc.trades_stream():
        pass


async def test_the_stream_gives_each_market_its_own_fills(events: Events, venue: Venue):
  """Two markets share the one subscription the client takes. Other traders, leverage
  updates and other collaterals are not the trader's fills."""
  btc_row = row(1, 'TradeOpenedMarket', size=0.5)
  eth_row = row(2, 'TradeOpenedMarket', size=2, tradeIndex=56, pair='ETH/USD')
  serve(venue, [btc_row, eth_row])

  async with venue.reader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    eth = await gtrade.perp.market('arbitrum-usdc:ETH/USD')
    async with btc.trades_stream() as btc_fills, eth.trades_stream() as eth_fills:
      await events.push(event(btc_row, address='0x' + '11' * 20))
      await events.push(event(btc_row, action='TradeLeverageUpdate'))
      await events.push(event(btc_row, collateralIndex='2'))
      await events.push(event(btc_row))
      await events.push(event(eth_row))
      async with asyncio.timeout(5):
        first = await anext(aiter(btc_fills))
        second = await anext(aiter(eth_fills))
    (past_eth, past_btc) = await gtrade.perp.trades_history(None, DAY, END)
  assert (first.id, first.qty, first.fee) == (past_btc.id, past_btc.qty, past_btc.fee)
  assert (second.id, second.qty) == (past_eth.id, past_eth.qty)


async def test_the_stream_waits_for_the_row(
  events: Events, venue: Venue, monkeypatch: pytest.MonkeyPatch
):
  """The history may trail the event."""
  monkeypatch.setattr(history, 'ROW_WAIT', timedelta(milliseconds=1))
  opened = row(1, 'TradeOpenedMarket', size=0.5)
  late: list[Row] = []
  serve(venue, late)
  async with venue.reader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    async with btc.trades_stream() as fills:
      await events.push(event(opened))
      while not venue.requests('GET', HISTORY):
        await asyncio.sleep(0.001)
      late.append(opened)
      async with asyncio.timeout(5):
        assert (await anext(aiter(fills))).id == '1'


async def test_the_stream_fails_rather_than_drop_a_fill(
  events: Events, venue: Venue, monkeypatch: pytest.MonkeyPatch
):
  """When the row never comes."""
  monkeypatch.setattr(history, 'ROW_WAIT', timedelta(0))
  serve(venue, [])
  async with venue.reader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    async with btc.trades_stream() as fills:
      await events.push(trade_event(pair='BTC/USD'))
      async with asyncio.timeout(5):
        with pytest.raises(NetworkError, match='does not show'):
          await anext(aiter(fills))


async def test_a_dropped_stream_raises_and_can_be_reopened(
  events: Events, venue: Venue
):
  """The fills in between are in `trades_history`."""
  opened = row(1, 'TradeOpenedMarket', size=0.5)
  serve(venue, [opened])
  async with venue.reader() as gtrade:
    btc = await gtrade.perp.market(MARKET)
    async with btc.trades_stream() as fills:
      await events.connected.wait()
      await events.drop()
      async with asyncio.timeout(5):
        with pytest.raises(NetworkError):
          await anext(aiter(fills))
    async with btc.trades_stream() as fills, asyncio.timeout(5):
      while not events.connections:
        await asyncio.sleep(0.001)
      await events.push(event(opened))
      assert (await anext(aiter(fills))).id == '1'
