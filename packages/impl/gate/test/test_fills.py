"""The account's fills and funding, from the history and from the stream."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from typing_extensions import Any
from typed_core import exceptions as typed
from tribulnation.sdk.core import MissingData, NetworkError
from tribulnation.sdk.market import ExchangeTrade, Market, PerpMarket, SpotMarket, Trade
from tribulnation.gate import GateMarket

from .fakes import Answers, Api, Channel, Paged

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
SECOND = timedelta(seconds=1)
PAIR_FILL: dict[str, Any] = {
  'id': '1',
  'create_time_ms': NOW,
  'currency_pair': 'BTC_USDT',
  'side': 'sell',
  'role': 'maker',
  'amount': Decimal(3),
  'price': Decimal(50000),
  'order_id': '7',
  'fee': Decimal('0.1'),
  'fee_currency': 'USDT',
  'text': 't-mine',
}
CONTRACT_FILL: dict[str, Any] = {
  'trade_id': '1',
  'create_time': NOW,
  'contract': 'BTC_USDT',
  'size': Decimal(-3),
  'role': 'taker',
  'price': Decimal(50000),
  'order_id': '7',
  'fee': Decimal('0.1'),
  'text': 't-mine',
}
EVENT: dict[str, Any] = {
  **{key: value for key, value in CONTRACT_FILL.items() if 'time' not in key},
  'id': '1',
  'create_time_ms': NOW,
}


async def history(market: Market, start: datetime, end: datetime) -> list[Trade]:
  """The market's fills."""
  return list(await market.trades_history(start, end))


async def read(market: Market, count: int) -> list[Trade]:
  """The next fills of a new reader."""
  fills: list[Trade] = []
  async with asyncio.timeout(2):
    async with market.trades_stream() as stream:
      async for fill in stream:
        fills.append(fill)
        if len(fills) == count:
          break
  return fills


async def test_a_spot_fill(spot: SpotMarket, api: Api):
  """Signed, with the caller's ID."""
  api('spot.my_trades_paged', Paged([[PAIR_FILL]]))
  assert await history(spot, NOW, NOW) == [
    Trade(
      id='1',
      order_id='7',
      client_order_id='t-mine',
      price=Decimal(50000),
      qty=Decimal(-3),
      time=NOW,
      maker=True,
      fee=Trade.Fee(amount=Decimal('0.1'), asset='USDT'),
      details=PAIR_FILL,
    )
  ]


async def test_a_perp_fill(perp: PerpMarket, api: Api):
  """In base units, the same in the history and in the stream."""
  api('futures.my_trades_timerange_paged', Paged([[CONTRACT_FILL]]))
  api('account.detail', Answers({'user_id': 42}))
  channel = api('streams.futures.usertrades', Channel([[{'result': [EVENT]}]]))
  for [fill] in (await history(perp, NOW, NOW), await read(perp, 1)):
    assert (fill.id, fill.order_id, fill.client_order_id) == ('1', '7', 't-mine')
    assert (fill.qty, fill.price, fill.time) == (Decimal('-0.03'), 50000, NOW)
    assert fill.maker is False
    assert fill.fee == Trade.Fee(amount=Decimal('0.1'), asset='USDT')
  assert channel.subscribed == [
    {'args': (42,), 'contracts': ['!all'], 'settle': 'usdt'}
  ]


@pytest.mark.parametrize(
  ('row', 'fee'),
  [
    ({'fee': Decimal(1), 'fee_currency': 'BTC'}, (1, 'BTC')),
    ({'fee': Decimal(-1), 'fee_currency': 'BTC'}, (-1, 'BTC')),
    ({'fee': Decimal(0), 'fee_currency': 'BTC', 'gt_fee': Decimal(2)}, (2, 'GT')),
    ({'fee': Decimal(0), 'gt_fee': Decimal(0), 'point_fee': Decimal(3)}, (3, 'POINT')),
    ({'fee': Decimal(0), 'fee_currency': 'BTC', 'gt_fee': Decimal(0)}, (0, 'BTC')),
    ({'fee': Decimal(1)}, None),
    ({}, None),
  ],
)
async def test_what_a_spot_fee_was_paid_in(
  spot: SpotMarket, api: Api, row: Any, fee: Any
):
  """The currency is never guessed."""
  plain = {key: value for key, value in PAIR_FILL.items() if 'fee' not in key}
  api('spot.my_trades_paged', Paged([[{**plain, **row}]]))
  [fill] = await history(spot, NOW, NOW)
  assert fill.fee == (None if fee is None else Trade.Fee(amount=fee[0], asset=fee[1]))


@pytest.mark.parametrize('text', ['web', 'api', '-', 'ao-1'])
async def test_texts_that_are_no_client_order_id(spot: SpotMarket, api: Api, text: str):
  """They say where the order came from."""
  api('spot.my_trades_paged', Paged([[{**PAIR_FILL, 'text': text}]]))
  [fill] = await history(spot, NOW, NOW)
  assert fill.client_order_id is None


@pytest.mark.parametrize('field', ['size', 'price', 'role', 'trade_id', 'create_time'])
async def test_a_fill_with_a_field_missing(perp: PerpMarket, api: Api, field: str):
  """It raises, instead of a fill of nothing."""
  row: dict[str, Any] = {
    key: value for key, value in CONTRACT_FILL.items() if key != field
  }
  api('futures.my_trades_timerange_paged', Paged([[row]]))
  with pytest.raises(MissingData):
    await history(perp, NOW, NOW)


async def test_spot_windows(spot: SpotMarket, api: Api):
  """At most 30 days each, without a gap, and a second more than asked at the end."""
  paged = api('spot.my_trades_paged', Paged([[]]))
  start, end = NOW, NOW + timedelta(days=70, milliseconds=500)
  await history(spot, start, end)
  windows = [(call['from_'], call['to']) for call in paged.calls]
  assert windows[0][1] == end + SECOND and windows[-1][0] == start
  assert all(to - from_ <= timedelta(days=30) for from_, to in windows)
  assert all(new[0] == old[1] for new, old in zip(windows, windows[1:]))
  assert len(windows) == 3
  for call in paged.calls:
    assert (call['currency_pair'], call['limit']) == ('BTC_USDT', 1000)


async def test_windows_in_a_zone_with_summer_time(spot: SpotMarket, api: Api):
  """30 days across the change of October are not an hour longer."""
  paged = api('spot.my_trades_paged', Paged([[]]))
  madrid = ZoneInfo('Europe/Madrid')
  start, end = (datetime(2026, month, 1, tzinfo=madrid) for month in (9, 12))
  await history(spot, start, end)
  for call in paged.calls:
    from_, to = (call[key].astimezone(timezone.utc) for key in ('from_', 'to'))
    assert to - from_ <= timedelta(days=30)


async def test_an_end_in_the_repeated_hour(
  venue: GateMarket, spot: SpotMarket, perp: PerpMarket, api: Api
):
  """The second 02:30 of the day, not the first, in every history."""
  end = datetime(2026, 10, 25, 2, 30, tzinfo=ZoneInfo('Europe/Madrid'), fold=1)
  start = datetime(2026, 10, 24, tzinfo=timezone.utc)
  names = (
    'spot.my_trades_paged',
    'futures.my_trades_timerange_paged',
    'futures.account_book_paged',
    'futures.funding_rate_history_paged',
  )
  reads = [api(name, Paged([[]])) for name in names]
  pairs, contracts = await venue.exchange('spot'), await venue.perp_exchange('perp')
  for market in (spot, perp):
    await market.trades_history(start, end)
  for exchange in (pairs, contracts):
    await exchange.trades_history(None, start, end)
  await perp.funding_payments(start, end)
  await contracts.funding_payments(None, start, end)
  await perp.funding_rates(start, end)
  assert [len(paged.calls) for paged in reads] == [2, 2, 2, 1]
  for call in (call for paged in reads for call in paged.calls):
    to = call['to'].astimezone(timezone.utc)
    assert to == datetime(2026, 10, 25, 1, 30, 1, tzinfo=timezone.utc)


async def test_the_perp_window(perp: PerpMarket, api: Api):
  """One walk, a second longer than asked."""
  paged = api('futures.my_trades_timerange_paged', Paged([[]]))
  await history(perp, NOW, NOW + SECOND)
  assert paged.calls == [
    {
      'args': ('usdt',),
      'contract': 'BTC_USDT',
      'from_': NOW,
      'to': NOW + 2 * SECOND,
      'limit': 1000,
    }
  ]


async def test_bounds_are_inclusive(perp: PerpMarket, api: Api):
  """To the microsecond, whatever Gate sends around them."""
  end = NOW + timedelta(milliseconds=500)
  tick = datetime.resolution
  rows: list[dict[str, Any]] = [
    {**CONTRACT_FILL, 'trade_id': str(id), 'create_time': time}
    for id, time in enumerate((NOW - tick, NOW, end, end + tick))
  ]
  api('futures.my_trades_timerange_paged', Paged([rows]))
  assert [fill.id for fill in await history(perp, NOW, end)] == ['1', '2']


async def test_fills_that_come_twice(spot: SpotMarket, api: Api):
  """Pages move, and windows share a second. A match with an own order is two fills."""
  other_side: dict[str, Any] = {**PAIR_FILL, 'side': 'buy', 'order_id': '8'}
  api('spot.my_trades_paged', Paged([[PAIR_FILL, other_side], [PAIR_FILL]]))
  fills = await history(spot, NOW - timedelta(days=40), NOW)
  assert [(fill.id, fill.order_id) for fill in fills] == [('1', '7'), ('1', '8')]


async def test_bounds_without_a_timezone(spot: SpotMarket, perp: PerpMarket):
  """They could mean any."""
  naive = datetime(2026, 1, 1)
  for market in (spot, perp):
    with pytest.raises(ValueError, match='timezone'):
      market.trades_history(naive, NOW)
  with pytest.raises(ValueError, match='timezone'):
    perp.funding_payments(NOW, naive)


async def test_fills_of_every_market(
  venue: GateMarket, api: Api, contract: dict[str, Any], gone: Answers
):
  """With their market, each contract in its own size, a delisted one too."""
  gone.rows = [{**contract, 'name': 'OLD_USDT', 'quanto_multiplier': Decimal(100)}]
  pairs = api('spot.my_trades_paged', Paged([[PAIR_FILL]]))
  rows: list[dict[str, Any]] = [
    CONTRACT_FILL,
    {**CONTRACT_FILL, 'contract': 'OLD_USDT'},
    {**CONTRACT_FILL, 'contract': 'OLD_USDT', 'trade_id': '2'},
  ]
  contracts = api('futures.my_trades_timerange_paged', Paged([rows]))
  spot, perp = await venue.exchange('spot'), await venue.exchange('perp')
  [pair] = await spot.trades_history(None, NOW, NOW)
  fills = [
    (fill.market_id, fill.qty)
    for fill in await perp.trades_history(None, NOW, NOW)
    if isinstance(fill, ExchangeTrade)
  ]
  assert isinstance(pair, ExchangeTrade)
  assert (pair.market_id, pair.qty) == ('BTC_USDT', -3)
  assert fills == [('BTC_USDT', Decimal('-0.03')), *[('OLD_USDT', -300)] * 2]
  assert len(gone.calls) == 1
  assert pairs.calls[0]['currency_pair'] is None
  assert contracts.calls[0]['contract'] is None


async def test_a_fill_of_a_new_contract(
  venue: GateMarket, api: Api, contract: dict[str, Any], gone: Answers
):
  """Gate's list is read again for it. A fill that has no contract even then raises."""
  row: dict[str, Any] = {**CONTRACT_FILL, 'contract': 'NEW_USDT'}
  api('futures.my_trades_timerange_paged', Paged([[row]]))
  perp = await venue.exchange('perp')
  with pytest.raises(MissingData, match='NEW_USDT'):
    await perp.trades_history(None, NOW, NOW)
  gone.rows = [{**contract, 'name': 'NEW_USDT'}]
  [fill] = await perp.trades_history(None, NOW, NOW)
  assert fill.qty == Decimal('-0.03')


async def test_funding(venue: GateMarket, perp: PerpMarket, api: Api):
  """Positive when received, each once, within the bounds."""
  row: dict[str, Any] = {
    'id': '1',
    'time': NOW,
    'change': Decimal(2),
    'contract': 'BTC_USDT',
  }
  paid: dict[str, Any] = {
    **row,
    'id': '2',
    'change': Decimal(-1),
    'contract': 'OLD_USDT',
  }
  late: dict[str, Any] = {**row, 'id': '3', 'time': NOW + SECOND}
  paged = api('futures.account_book_paged', Paged([[row, paid, late], [row]]))
  [first, second] = await perp.funding_payments(NOW, NOW)
  assert (first.amount, second.amount, first.time) == (2, -1, NOW)
  every = await (await venue.perp_exchange('perp')).funding_payments(None, NOW, NOW)
  assert [payment.market_id for payment in every] == ['BTC_USDT', 'OLD_USDT']
  window: dict[str, Any] = {
    'type': 'fund',
    'from_': NOW,
    'to': NOW + SECOND,
    'limit': 1000,
  }
  assert paged.calls == [
    {'args': ('usdt',), 'contract': 'BTC_USDT', **window},
    {'args': ('usdt',), 'contract': None, **window},
  ]


@pytest.mark.parametrize('name', [{}, {'contract': ''}])
async def test_funding_without_a_contract(venue: GateMarket, api: Api, name: Any):
  """As on Gate's older rows: not a payment of nothing, and not left out."""
  row: dict[str, Any] = {'id': '1', 'time': NOW, 'change': Decimal(1), **name}
  api('futures.account_book_paged', Paged([[row]]))
  exchange = await venue.perp_exchange('perp')
  with pytest.raises(MissingData):
    await exchange.funding_payments(None, NOW, NOW)


async def test_funding_without_an_amount(perp: PerpMarket, api: Api):
  """It is not 0."""
  row: dict[str, Any] = {'id': '1', 'time': NOW, 'contract': 'BTC_USDT'}
  api('futures.account_book_paged', Paged([[row]]))
  with pytest.raises(MissingData):
    await perp.funding_payments(NOW, NOW)


async def test_markets_share_one_stream(
  venue: GateMarket, pairs: Answers, pair: dict[str, Any], api: Api
):
  """Each reads its own fills, once, though Gate repeats one."""
  pairs.rows = [pair, {**pair, 'id': 'ETH_USDT', 'base': 'ETH'}]
  first: dict[str, Any] = {**PAIR_FILL, 'id': 1}
  other: dict[str, Any] = {**first, 'id': 2, 'currency_pair': 'ETH_USDT'}
  last: dict[str, Any] = {**PAIR_FILL, 'id': 3}
  messages: list[dict[str, Any]] = [
    {'result': [first, other]},
    {'result': [first, last, {**other, 'id': 4}]},
  ]
  channel = api('streams.spot.usertrades', Channel([messages]))
  btc = await venue.spot_market('spot:BTC_USDT')
  eth = await venue.spot_market('spot:ETH_USDT')
  mine, theirs, again = await asyncio.gather(read(btc, 2), read(eth, 2), read(btc, 2))
  assert [fill.id for fill in mine] == [fill.id for fill in again] == ['1', '3']
  assert [fill.id for fill in theirs] == ['2', '4']
  assert channel.subscribed == [{'args': (['!all'],)}] and channel.unsubscribed == 1


async def test_a_stream_that_breaks(spot: SpotMarket, api: Api):
  """It ends with an error of the SDK, and a new reader starts another."""
  lost = typed.NetworkError('lost')
  message: dict[str, Any] = {'result': [{**PAIR_FILL, 'id': 1}]}
  api('streams.spot.usertrades', Channel([[lost], [message]]))
  with pytest.raises(NetworkError, match='lost'):
    await read(spot, 1)
  assert len(await read(spot, 1)) == 1


async def test_a_stream_that_is_still_closing(spot: SpotMarket, api: Api):
  """The client refuses a second subscription; the caller can try again."""
  api('streams.spot.usertrades', Answers(RuntimeError('already subscribed')))
  with pytest.raises(NetworkError, match='fills of spot is still closing'):
    await read(spot, 1)


async def test_a_perp_stream_without_a_user_id(perp: PerpMarket, api: Api):
  """Gate needs it to subscribe."""
  api('account.detail', Answers({}))
  with pytest.raises(MissingData):
    await read(perp, 1)
