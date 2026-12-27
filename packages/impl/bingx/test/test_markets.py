"""Clients, discovery, rules, tickers, balances and candles."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from typed_bingx.core.envelope import error

from tribulnation.bingx import BingXMarket
from tribulnation.sdk.core import BadRequest
from tribulnation.sdk.market import Balance, Fees

from .conftest import T0, Clock, Fake, symbol_row

D = Decimal


@pytest.mark.parametrize(
  ('key', 'secret'), [(None, None), ('k', None), (None, 's'), ('k', ''), (' ', 's')]
)
def test_a_missing_credential_is_never_read_from_the_environment(
  monkeypatch: pytest.MonkeyPatch, key: str | None, secret: str | None
):
  """The client would fill the gap with another account's credential."""
  monkeypatch.setenv('BINGX_API_KEY', 'other key')
  monkeypatch.setenv('BINGX_API_SECRET', 'other secret')
  with pytest.raises(ValueError, match='api_secret'):
    BingXMarket.new(api_key=key, api_secret=secret)


def test_credentials_reach_the_client():
  """Both are used as given, and a public venue has none."""
  venue = BingXMarket.new(api_key='k', api_secret='s')
  credentials = venue.shared.client.client.http.credentials
  assert credentials is not None
  assert (credentials.api_key, credentials.api_secret) == ('k', 's')
  public = BingXMarket.new(public=True)
  assert public.shared.client.client.http.credentials is None


async def test_exchanges():
  """Demo trading has no spot, and one pool for all its perpetuals."""
  live = BingXMarket.new(public=True)
  assert live.venue_id == 'bingx'
  assert [e['id'] for e in await live.exchanges()] == ['spot', 'perp']
  spot, perp = await live.exchange('spot'), await live.exchange('perp')
  assert (spot.id, spot.kind) == ('bingx:spot', 'spot')
  assert (perp.id, perp.kind) == ('bingx:perp', 'perp')
  assert (await live.perp_exchange('perp.USDC')).id == 'bingx:perp.USDC'
  demo = BingXMarket.new(public=True, demo=True)
  assert demo.venue_id == 'bingx_testnet'
  assert [e['id'] for e in await demo.exchanges()] == ['perp']
  assert (await demo.exchange('perp')).id == 'bingx_testnet:perp'
  for venue, id in [
    (live, 'swap'),
    (live, 'perp.VST'),
    (demo, 'spot'),
    (demo, 'perp.USDT'),
  ]:
    with pytest.raises(ValueError, match=id):
      await venue.exchange(id)


async def test_markets_are_the_pairs_online(fake: Fake):
  """Pairs closed to API trading are listed, delisted ones are not, and one request
  serves them all."""
  fake.market.symbols.return_value = {
    'symbols': [
      symbol_row('BTC-USDT'),
      symbol_row('X-OLD-USDT', apiStateBuy=False, apiStateSell=False),
      symbol_row('ZRX-USDT', status=0),
    ]
  }
  assert await fake.exchange.markets() == ['BTC-USDT', 'X-OLD-USDT']
  market = await fake.exchange.market('X-OLD-USDT')
  rules = await market.rules()
  assert (rules.base, rules.quote, rules.api) == ('X-OLD', 'USDT', False)
  with pytest.raises(ValueError, match='ZRX-USDT'):
    await fake.exchange.market('ZRX-USDT')
  assert fake.market.symbols.await_count == 1


async def test_rules(fake: Fake):
  """The minimum is a value; what BingX does not publish stays `None`."""
  rules = await fake.btc.rules()
  assert (rules.tick_size, rules.step_size) == (D('0.01'), D('0.0001'))
  assert (rules.min_value, rules.fixed_min_qty, rules.max_qty) == (D('0.5'), None, None)
  assert (rules.fee_asset, rules.fees, rules.api) == (None, None, True)
  await fake.btc.rules(refetch=True)
  assert fake.market.symbols.await_count == 2


async def test_rules_are_read_again_after_an_hour(fake: Fake, clock: Clock):
  """On spot and perpetuals: an old step would let BingX cut a price or size."""
  for now, reads in (0, 1), (3599, 1), (3600, 2):
    clock.now = now
    await fake.btc.rules()
    await fake.perp.rules()
    assert fake.market.symbols.await_count == reads
    assert fake.swap_market.contracts.await_count == reads


async def test_tickers(fake: Fake):
  """An empty side is `None`, and suspended pairs are dropped."""
  fake.market.symbols.return_value = {
    'symbols': [symbol_row('BTC-USDT'), symbol_row('VOL-USDT')]
  }
  row = {'lastPrice': D(100), 'volume': D(3), 'quoteVolume': D(300)}
  quote = {'bidPrice': D(99), 'bidQty': D(1), 'askPrice': D(101), 'askQty': D(2)}
  fake.market.ticker.return_value = [
    {'symbol': 'BTC-USDT', **row, **quote},
    {'symbol': 'VOL-USDT', **row},
    {'symbol': 'GONE-USDT', **row, **quote},
  ]
  tickers = await fake.exchange.tickers()
  assert set(tickers) == {'BTC-USDT', 'VOL-USDT'}
  btc, vol = tickers['BTC-USDT'], tickers['VOL-USDT']
  assert (btc.last, btc.bid, btc.bid_qty, btc.ask, btc.ask_qty) == (100, 99, 1, 101, 2)
  assert (btc.base_volume_24h, btc.quote_volume_24h) == (3, 300)
  assert (vol.last, vol.bid, vol.ask) == (100, None, None)
  assert set(await fake.exchange.tickers(['BTC-USDT', 'GONE-USDT'])) == {'BTC-USDT'}
  assert fake.market.ticker.await_count == 2
  assert await fake.exchange.tickers([]) == {}
  assert fake.market.ticker.await_count == 2


async def test_balances(fake: Fake):
  """What orders hold counts in the total, a missing asset is zero, and a `ttl` shares
  the one read of the account."""
  fake.spot_balance.return_value = {
    'balances': [{'asset': 'USDT', 'free': D(70), 'locked': D(30)}]
  }
  balances = await fake.btc.balances()
  assert balances.quote == Balance(total=D(100), free=D(70))
  assert balances.base == Balance(total=D(0), free=D(0))
  assert fake.spot_balance.await_count == 1
  ttl = timedelta(minutes=1)
  assert await fake.exchange.balance('USDT', ttl=ttl) == balances.quote
  assert fake.spot_balance.await_count == 1


async def test_fees(fake: Fake):
  """The account's rates on the pair, as fractions."""
  fake.trade.commission_rate.return_value = {
    'makerCommissionRate': D('0.0005'),
    'takerCommissionRate': D('0.001'),
  }
  fees = await fake.btc.fees()
  assert fees == Fees.symmetric(maker=D('0.0005'), taker=D('0.001'))
  fake.trade.commission_rate.assert_awaited_once_with('BTC-USDT')


async def test_candles_are_read_in_utc_windows(fake: Fake):
  """Windows of 1000 opens leave out their end, which BingX includes, and come out oldest
  first."""
  hour = timedelta(hours=1)

  async def klines(symbol: str, **request: object):
    """The last two candles of the window, newest first, as BingX answers."""
    last = request['end_time']
    assert request['time_zone'] == 0 and request['limit'] == 1000
    assert isinstance(last, type(T0))
    opens = last.replace(minute=0, second=0, microsecond=0)
    values = (D(1), D(4), D(1), D(2), D(10))
    return [(time, *values, time + hour, D(20)) for time in (opens, opens - hour)]

  fake.market.klines = AsyncMock(side_effect=klines)
  end = T0 + 1001 * hour
  pages = [page async for page in fake.btc.candles('1h', T0, end)]
  requests = [c.kwargs for c in fake.market.klines.await_args_list]
  millisecond = timedelta(milliseconds=1)
  assert [(r['start_time'], r['end_time']) for r in requests] == [
    (T0, T0 + 1000 * hour - millisecond),
    (T0 + 1000 * hour, end - millisecond),
  ]
  opens = [[candle.time for candle in page] for page in pages]
  assert opens == [
    [T0 + 998 * hour, T0 + 999 * hour],
    [T0 + 1000 * hour],  # The one before it is outside the window.
  ]
  candle = pages[0][0]
  assert (candle.open, candle.high, candle.low, candle.close) == (1, 4, 1, 2)
  assert (candle.volume, candle.quote_volume) == (10, 20)


async def test_candles_too_old_raise(fake: Fake):
  """BingX's refusal is not an empty answer."""
  fake.market.klines.side_effect = error(100204, 'no data')
  with pytest.raises(BadRequest):
    await fake.btc.candles('1m', T0, T0 + timedelta(hours=1))
