"""Discovery, snapshots, rules and what is not served, through the public API against
GMX's recorded answers."""

import json
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import partial

import pytest
from tribulnation.gmx import GMXMarket, Report
from tribulnation.gmx.market.markets import GMXPerpMarket
from tribulnation.sdk import MarketSDK, ReportSDK
from tribulnation.sdk.core import ApiError, MissingData
from tribulnation.sdk.impl import accounts
from tribulnation.sdk.market import Ticker

from .conftest import ETH, ETH_ADDRESS, PEPE, XRP, Venue, eth_row
from .wallet import KEY, OWNER, WETH

LIST, TICKERS = 'GET /v1/markets', 'GET /v1/markets/tickers'
XAU = 'arbitrum-sepolia-usdc:0x860F6B4B2F218885935C306B1c782a864ed2d67f'


async def test_markets_are_the_perpetuals_of_usdc_pools(venue: Venue, gmx: GMXMarket):
  """Swap-only and USDG pools are left out, from one cached read."""
  assert [row['id'] for row in await gmx.exchanges()] == ['arbitrum-usdc']
  assert set(await gmx.perp.markets()) == {ETH, XRP, PEPE}
  assert set(await gmx.perp.markets()) == {ETH, XRP, PEPE}
  assert len(venue.requests(LIST)) == 1


@pytest.mark.parametrize('change', ['delisted', 'disabled'])
async def test_a_market_that_takes_no_orders_still_opens(
  venue: Venue, gmx: GMXMarket, change: str
):
  """A position left on it has to be closed."""
  if change == 'delisted':
    eth_row(venue.answers['GET /v1/markets'])['isListed'] = False
  else:
    eth_row(venue.answers['GET /v1/markets/config'])['isDisabled'] = True
  assert ETH not in await gmx.perp.markets()
  market = await gmx.perp.market(ETH)
  assert market.id == f'gmx:arbitrum-usdc:{ETH}'
  assert not (await market.rules()).api
  assert list(await gmx.perp.tickers([ETH])) == [ETH]


@pytest.mark.parametrize(
  'id',
  [
    ETH_ADDRESS,
    XAU,
    'arbitrum-usdc:ETH/USD [WETH-USDC]',
    ETH.lower(),
  ],
)
async def test_malformed_market_ids_are_refused(gmx: GMXMarket, id: str):
  """Without the exchange, of the other chain, GMX's name, or without the checksum."""
  with pytest.raises(ValueError, match='checksummed address'):
    await gmx.perp.market(id)
  with pytest.raises(ValueError, match='checksummed address'):
    await gmx.perp.tickers([id])


@pytest.mark.parametrize(
  'address',
  [
    WETH,
    '0xc9ED746D613eEfC0F196658f6030e90482593004',
    '0xB686BcB112660343E6d15BDb65297e110C8311c4',
  ],
)
async def test_markets_not_served_are_refused(gmx: GMXMarket, address: str):
  """Unknown, of a USDG pool, or swap-only."""
  with pytest.raises(ValueError, match='has no market'):
    await gmx.perp.market(f'arbitrum-usdc:{address}')
  with pytest.raises(ValueError, match='has no market'):
    await gmx.perp.tickers([f'arbitrum-usdc:{address}'])


async def test_another_exchange_is_refused(gmx: GMXMarket):
  """There is one per chain."""
  with pytest.raises(ValueError, match='arbitrum-usdg'):
    await gmx.exchange('arbitrum-usdg')


async def test_rules_are_the_contracts_units(eth: GMXPerpMarket):
  """Prices have 30 decimals less the token's 18. The fee rates are in the details."""
  rules = await eth.rules()
  assert (rules.tick_size, rules.step_size) == (Decimal('1e-12'), Decimal('1e-18'))
  assert (rules.min_value, rules.fee_asset, rules.api) == (Decimal(1), 'USDC', True)
  assert rules.fees is None
  config, ticker = rules.details['config'], rules.details['ticker']
  assert config['positionFeeFactorForBalanceWasImproved'] == 4 * 10**26
  assert config['positionFeeFactorForBalanceWasNotImproved'] == 6 * 10**26
  assert {'fundingRateLong', 'borrowingRateShort'} <= ticker.keys()


async def test_rules_refetch_whether_the_session_is_open(
  venue: Venue, eth: GMXPerpMarket
):
  """Within a minute the last answer serves, unless a new one is asked for."""
  assert (await eth.rules()).api
  for row in venue.answers['GET /markets/state']['markets']:
    row['status'] = 'closed'
  assert (await eth.rules()).api
  assert not (await eth.rules(refetch=True)).api


async def test_index_is_read_again_each_time(venue: Venue, eth: GMXPerpMarket):
  """From the oracle, so also without GMX's API."""
  venue.failing[TICKERS] = 0
  assert await eth.index() == 1600
  venue.wallet.prices[WETH] = 1601 * 10**12
  assert await eth.index() == 1601


async def test_kpepe_is_priced_per_pepe(gmx: GMXMarket):
  """The `k` is only in the name."""
  stats = (await gmx.perp.perp_stats([PEPE]))[PEPE]
  assert stats.index == stats.mark == Decimal('0.000003791914')
  assert stats.open_interest == Decimal('544712293.539863044061383856')


async def test_perp_stats_have_no_funding(gmx: GMXMarket):
  """Each side pays another rate. Open interest is both sides' tokens."""
  stats = await gmx.perp.perp_stats()
  assert set(stats) == {ETH, XRP, PEPE}
  assert stats[ETH].open_interest == Decimal('4194.721514168393394738')
  assert stats[ETH].funding is None and stats[ETH].next_funding_time is None
  assert await gmx.perp.perp_stats([]) == {}


async def test_a_market_without_a_price_is_missing(
  venue: Venue, gmx: GMXMarket, eth: GMXPerpMarket
):
  """Reading every market leaves it out; naming it raises."""
  rows = venue.answers['GET /v1/markets/tickers']
  rows.remove(eth_row(rows))
  del venue.wallet.prices[WETH]
  assert ETH not in await gmx.perp.perp_stats()
  named = partial(gmx.perp.perp_stats, [ETH])
  for read in (named, eth.index, eth.remaining_position_limit):
    with pytest.raises(MissingData) as error:
      await read()
    assert error.value.market_id == ETH


async def test_tickers_are_the_last_fill_and_the_volume(venue: Venue, gmx: GMXMarket):
  """Joined by address, since GMX's services name the markets differently."""
  tickers = await gmx.perp.tickers()
  assert tickers[ETH] == Ticker(
    last=Decimal('1593.784724162513'), quote_volume_24h=Decimal('2042767.764723918')
  )
  assert tickers[PEPE] == Ticker(last=None, quote_volume_24h=Decimal(0))
  (body,) = venue.requests('POST /graphql')
  variables = json.loads(body)['variables']
  day_ago = datetime.now(timezone.utc) - timedelta(days=1)
  assert variables['chain'] == 42161
  assert variables['since'] == pytest.approx(day_ago.timestamp(), abs=60)


async def test_tickers_of_no_market_ask_nothing(venue: Venue, gmx: GMXMarket):
  """An empty selection is not every market."""
  assert await gmx.perp.tickers([]) == {}
  assert venue.calls == []


async def test_bulk_reads_are_shared_when_the_caller_allows(
  venue: Venue, gmx: GMXMarket
):
  """`ttl` says how old an answer may be; without it, each call asks again."""
  await gmx.perp.perp_stats()
  await gmx.perp.perp_stats(ttl=timedelta(minutes=1))
  assert len(venue.requests(TICKERS)) == 1
  await gmx.perp.perp_stats()
  assert len(venue.requests(TICKERS)) == 2


async def test_remaining_position_limit_is_the_capacity(
  gmx: GMXMarket, eth: GMXPerpMarket
):
  """In USD, from the figure GMX checks orders against."""
  limit = await eth.remaining_position_limit()
  assert limit.long == pytest.approx(Decimal('31257139.208046742763646146'))
  assert limit.short == pytest.approx(Decimal('27746849.268092223647834216'))
  full = await (await gmx.perp.market(XRP)).remaining_position_limit()
  assert (full.long, full.short) == (0, 0)


async def test_a_stale_capacity_is_missing(venue: Venue, eth: GMXPerpMarket):
  """GMX says when its data is old."""
  eth_row(venue.answers['GET /v1/markets/tickers'])['capacityShort'] = {
    'availableLiquidity': '27746849268092223647834216665170416274',
    'baseAvailableLiquidity': '27746849268092223647834216665170416274',
    'jitAvailableLiquidity': '0',
    'limitingFactor': 'reserve',
    'jitDataStatus': 'available',
    'marketDataStatus': 'stale',
  }
  with pytest.raises(MissingData):
    await eth.remaining_position_limit()


async def test_a_venue_error_becomes_the_sdk_error(venue: Venue, gmx: GMXMarket):
  """Every request translates the client's errors."""
  venue.failing[LIST] = 503
  with pytest.raises(ApiError):
    await gmx.perp.markets()


async def test_the_testnet_is_its_own_venue(venue: Venue):
  """Another chain, exchange and collateral."""
  async with venue.market('gmx_testnet') as gmx:
    assert await gmx.perp.markets() == [XAU]
    market = await gmx.perp.market(XAU)
    assert (market.id, market.venue_id) == (
      f'gmx_testnet:arbitrum-sepolia-usdc:{XAU}',
      'gmx_testnet',
    )
    assert await market.index() == Decimal('3647.395')
    assert (await market.rules()).fee_asset == 'USDC.SG'
    assert (await gmx.perp.tickers())[XAU].last is None


@pytest.mark.parametrize(
  ('account', 'chain'),
  [
    (accounts.GMX(public=True), 'arbitrum'),
    (accounts.GMX(venue='gmx_testnet', public=True), 'arbitrum-sepolia'),
  ],
)
def test_the_account_chooses_the_chain(account: accounts.GMX, chain: str):
  """By its venue name."""
  account.verify_env_vars()
  venue = MarketSDK({'main': account}).all['main']
  assert isinstance(venue, GMXMarket)
  assert (venue.id, venue.shared.client.chain) == ('main', chain)


def test_an_account_of_one_wallet():
  """Its key trades and stands for its address; the address alone reads."""
  trades = accounts.GMX(private_key=KEY, max_order_fee=Decimal(1))
  reads = accounts.GMX(address=OWNER)
  configured = {'trades': trades, 'reads': reads}
  for venue in MarketSDK(configured).all.values():
    assert isinstance(venue, GMXMarket) and venue.shared.address == OWNER
    assert (venue.shared.max_order_fee == 1) == (venue.id == 'trades')
  for report in ReportSDK(configured).all.values():
    assert isinstance(report, Report) and report.shared.address == OWNER


START = datetime(2026, 12, 26, tzinfo=timezone.utc)
END = datetime(2026, 12, 27, tzinfo=timezone.utc)
UNSERVED: dict[str, tuple[Callable[[GMXPerpMarket], Awaitable[object]], str]] = {
  'candles': (lambda m: m.candles('1h', START, END), 'oracle price'),
  'next_funding': (lambda m: m.next_funding(), 'every second'),
  'funding_rates': (lambda m: m.funding_rates(START, END), 'every second'),
  'funding_payments': (lambda m: m.funding_payments(START, END), 'every second'),
}
"""How to call each method GMX cannot serve, and part of the reason it gives."""


@pytest.mark.parametrize('method', UNSERVED)
async def test_what_the_venue_cannot_serve_says_why(
  venue: Venue, eth: GMXPerpMarket, method: str
):
  """Without asking the venue anything."""
  call, reason = UNSERVED[method]
  asked = len(venue.calls)
  with pytest.raises(NotImplementedError, match=reason):
    await call(eth)
  assert len(venue.calls) == asked
