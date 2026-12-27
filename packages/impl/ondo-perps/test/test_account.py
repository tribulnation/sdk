"""Balances, positions, margin, leverage, and the account's histories and fills."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import asyncio

import pytest
from typing_extensions import Any

from tribulnation.ondo_perps import OndoPerpsMarket
from tribulnation.sdk.core import ApiError, BadRequest, NetworkError
from tribulnation.sdk.market import Balance, PerpPosition, Trade

from .conftest import Fake, fill_row, iso, result

BTC = 'BTC-USD.P'
START = datetime(2026, 12, 27, 10, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
MARGIN: dict[str, Any] = {
  'walletBalance': '9.830044',
  'realizedPnl': '-0.1346',
  'unrealizedPnl': '-0.007059',
  'marginBalance': '9.822985',
  'usedMargin': '0.449754',
  'availableMargin': '9.373231',
  'withdrawableMargin': '9.373231',
  'maintenanceMarginRequirement': '0.224877',
  'totalMaintenanceMargin': '1.624938',
  'marginRatio': '0.0229',
  'leverage': '0.7',
  'underLiquidation': False,
  'totalFundingPayments': '0',
  'totalTradingFees': '0.025656',
  'totalPnL': '-0.167315',
  'netInvested': '9.964644',
}
"""The margin of a small account, as recorded on the sandbox on 2026-12-27."""


def position(**changes: Any) -> dict[str, Any]:
  """A long BTC position, in the shape recorded on the sandbox on 2026-12-27."""
  row: dict[str, Any] = {
    'market': BTC,
    'direction': 'long',
    'netQuantity': '0.002',
    'averageEntryPrice': '1596.3',
    'usedMargin': '0.12742704',
    'unrealizedPnl': '-0.006923',
    'markPrice': '1592.838394',
    'liquidationPrice': '0',
    'bankruptcyPrice': '0',
    'maintenanceMargin': '0.06371352',
    'notionalValue': '3.185676',
    'leverage': '25',
    'netFundingSinceNeutral': '0',
    'returnOnEquity': '-0.0542',
  }
  return row | changes


def coin(name: str, total: str, free: str) -> dict[str, Any]:
  """One spot balance."""
  held = {'coin': name, 'total': total, 'free': free}
  return {**held, 'reserved': '0', 'usdValue': '0'}


async def test_spot_balances(venue: OndoPerpsMarket, fake: Fake):
  """Both assets from one read; an asset that is not listed is zero."""
  fake.replies['/v1/spot/balances'] = result(
    [coin('SPY', '2', '1.5'), coin('USDC', '6', '4')]
  )
  held = await (await venue.spot.market('SPY-USDC')).balances()
  assert held.base == Balance(total=Decimal(2), free=Decimal('1.5'))
  assert held.quote == Balance(total=Decimal(6), free=Decimal(4))
  assert len(fake.asked('/v1/spot/balances')) == 1
  assert await venue.spot.balance('USDC') == held.quote
  assert await venue.spot.balance('NOPE') == Balance(total=Decimal(0), free=Decimal(0))


@pytest.mark.parametrize(
  'rows,expected',
  [
    ([], PerpPosition()),
    ([position(market='ETH-USD.P')], PerpPosition()),
    (
      [position()],
      PerpPosition(size=Decimal('0.002'), entry_price=Decimal('1596.3')),
    ),
    (
      [position(direction='short', liquidationPrice='6290.9')],
      PerpPosition(
        size=Decimal('-0.002'),
        entry_price=Decimal('1596.3'),
        liquidation_price=Decimal('6290.9'),
      ),
    ),
  ],
)
async def test_positions(
  venue: OndoPerpsMarket,
  fake: Fake,
  rows: list[dict[str, Any]],
  expected: PerpPosition,
):
  """A short's size is negative, and a liquidation price of zero is none."""
  fake.replies['/v1/perps/positions'] = result(rows)
  assert await (await venue.perp.market(BTC)).perp_position() == expected


async def test_collateral(venue: OndoPerpsMarket, fake: Fake):
  """The one margin wallet, with the leverage of what is open. The maintenance margin is
  the positions', without that of resting orders."""
  fake.replies['/v1/perps/balance'] = result(MARGIN)
  fake.replies['/v1/perps/positions'] = result(
    [position(), position(market='ETH-USD.P', direction='short', notionalValue='1')]
  )
  held = await (await venue.perp.market(BTC)).perp_collateral()
  assert held.equity == Decimal('9.822985')
  assert held.free_collateral == Decimal('9.373231')
  assert held.initial_margin == Decimal('0.449754')
  assert held.maintenance_margin == Decimal('0.224877')
  assert held.leverage == Decimal('4.185676') / held.equity
  assert held.margin_mode == 'cross'
  assert await venue.perp.perp_collateral() == held


async def test_an_empty_account_has_no_leverage(venue: OndoPerpsMarket, fake: Fake):
  """Rather than a division by zero."""
  fake.replies['/v1/perps/balance'] = result({**MARGIN, 'marginBalance': '0'})
  fake.replies['/v1/perps/positions'] = result([])
  assert (await venue.perp.perp_collateral()).leverage == 0


async def test_the_collateral_of_an_unknown_market(venue: OndoPerpsMarket):
  """It raises, though one wallet backs every market."""
  with pytest.raises(ValueError):
    await venue.perp.perp_collateral('NOPE')


async def test_set_leverage(venue: OndoPerpsMarket, fake: Fake):
  """The next `leverage()` is a new read, however old an answer it accepts."""
  market = await venue.perp.market(BTC)
  fake.replies['POST /v1/perps/leverage'] = result(None)
  await market.leverage(ttl=HOUR)
  await market.set_leverage(Decimal(7))
  await market.leverage(ttl=HOUR)
  assert fake.writes == [('POST /v1/perps/leverage', {'market': BTC, 'leverage': '7'})]
  assert len(fake.asked('/v1/perps/leverage')) == 2


async def test_leverage_after_an_unknown_outcome(venue: OndoPerpsMarket, fake: Fake):
  """It may have changed, so the next read is a new one."""
  market = await venue.perp.market(BTC)
  await market.leverage(ttl=HOUR)
  fake.fail(502)
  with pytest.raises(ApiError):
    await market.set_leverage(Decimal(7))
  await market.leverage(ttl=HOUR)
  assert len(fake.asked('/v1/perps/leverage')) == 2


async def test_leverage_the_market_does_not_allow(venue: OndoPerpsMarket, fake: Fake):
  """It is not sent; one the venue refuses raises `BadRequest`."""
  market = await venue.perp.market(BTC)
  for value in ('0', '2.5', '1000'):
    with pytest.raises(ValueError):
      await market.set_leverage(Decimal(value))
  assert fake.writes == []
  fake.fail(400, 'invalid_leverage')
  with pytest.raises(BadRequest):
    await market.set_leverage(Decimal(7))


async def test_trades_history(venue: OndoPerpsMarket, fake: Fake):
  """Every page, with inclusive bounds, although the venue rounds them to
  milliseconds."""
  end = START + timedelta(hours=1, microseconds=300)
  inside = [fill_row(str(i), end - timedelta(seconds=i)) for i in range(1500)]
  late = fill_row('late', end + timedelta(microseconds=1))
  early = fill_row('early', START - timedelta(microseconds=1))
  fake.rows['/v1/perps/fills'] = [late, *inside, fill_row('first', START), early]
  market = await venue.perp.market(BTC)
  trades = await market.trades_history(START, end)
  assert [t.id for t in trades] == [*(str(i) for i in range(1500)), 'first']
  assert {q['market'] for q in fake.asked('/v1/perps/fills')} == {BTC}
  first = trades[0]
  assert (first.qty, first.maker) == (Decimal('0.002'), False)
  assert first.fee == Trade.Fee(amount=Decimal('0.001117'), asset='USDC')


async def test_spot_fees_are_in_the_asset_received(venue: OndoPerpsMarket, fake: Fake):
  """The base of a buy, the quote of a sell."""
  fake.rows['/v1/spot/fills'] = [
    fill_row('1', START, market='SPY-USDC', side='buy'),
    fill_row('2', START, market='SPY-USDC', side='sell'),
  ]
  market = await venue.spot.market('SPY-USDC')
  buy, sell = await market.trades_history(START, START + HOUR)
  assert buy.fee is not None and buy.fee.asset == 'SPY'
  assert sell.fee is not None and sell.fee.asset == 'USDC'
  assert (buy.qty, sell.qty) == (Decimal('0.002'), Decimal('-0.002'))


async def test_exchange_wide_history(venue: OndoPerpsMarket, fake: Fake):
  """Every market of the exchange, one that is no longer listed included."""
  fake.rows['/v1/perps/fills'] = [
    fill_row('1', START),
    fill_row('2', START, market='GONE-USD.P'),
  ]
  trades = await venue.perp.trades_history(None, START, START + HOUR)
  assert [t.market_id for t in trades] == [BTC, 'GONE-USD.P']
  assert 'market' not in fake.asked('/v1/perps/fills')[0]


async def test_funding_payments(venue: OndoPerpsMarket, fake: Fake):
  """The venue's sign is the SDK's: positive when received."""
  paid = {
    'market': BTC,
    'markPrice': '1592.8',
    'positionSize': '0.002',
    'positionDirection': 'long',
    'rate': '0.0000063',
    'payer': 'long',
  }
  fake.rows['/v1/perps/funding_fees'] = [
    {**paid, 'time': iso(START + HOUR), 'amount': '-0.02'},
    {**paid, 'time': iso(START), 'amount': '0.01', 'market': 'GONE-USD.P'},
    {**paid, 'time': iso(START - HOUR), 'amount': '5'},
  ]
  payments = await venue.perp.funding_payments(None, START, START + HOUR)
  assert [(p.market_id, p.amount) for p in payments] == [
    (BTC, Decimal('-0.02')),
    ('GONE-USD.P', Decimal('0.01')),
  ]
  market = await venue.perp.market(BTC)
  assert len(await market.funding_payments(START, START + HOUR)) == 2
  assert [q.get('market') for q in fake.asked('/v1/perps/funding_fees')] == [None, BTC]


@pytest.mark.parametrize(
  'market,channel',
  [('perp:BTC-USD.P', 'fillsPerps'), ('spot:SPY-USDC', 'fillsSpot')],
)
async def test_trades_stream(
  venue: OndoPerpsMarket, fake: Fake, market: str, channel: str
):
  """One subscription for every consumer, each with only its market's fills."""
  symbol = market.partition(':')[2]
  found = await venue.market(market)
  async with found.trades_stream() as first, found.trades_stream() as second:
    await fake.push(channel, fill_row('1', START, market='OTHER'))
    await fake.push(channel, fill_row('2', START, market=symbol))
    for stream in (first, second):
      trade = await asyncio.wait_for(anext(aiter(stream)), 5)
      assert trade.id == '2'
  subscribed = [f['channel'] for f in fake.frames if f['op'] == 'subscribe']
  assert subscribed == [channel]


@pytest.mark.parametrize('sequence', [8, 1])
async def test_a_skipped_fill_ends_the_stream(
  venue: OndoPerpsMarket, fake: Fake, sequence: int
):
  """Numbers count by market. One may repeat, but not jump, nor start again."""
  market = await venue.perp.market(BTC)
  async with market.trades_stream() as stream:
    trades = aiter(stream)
    await fake.push('fillsPerps', fill_row('x', START, market='OTHER'), sequence=9)
    for number in (4, 5, 5, 6):
      await fake.push('fillsPerps', fill_row(str(number), START), sequence=number)
      assert (await asyncio.wait_for(anext(trades), 5)).id == str(number)
    await fake.push('fillsPerps', fill_row('late', START), sequence=sequence)
    with pytest.raises(NetworkError, match='skipped'):
      await asyncio.wait_for(anext(trades), 5)
