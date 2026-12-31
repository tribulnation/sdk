"""`margin()` on perpetuals and spot: the figures, the accounts it refuses, its requests."""

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from typing_extensions import Any, AsyncIterator, cast

from typed_core.util import Stream, StreamManager
from typed_lighter import Lighter
from tribulnation.lighter.core import DETAILS_TTL, Shared
from tribulnation.lighter.market import stats
from tribulnation.lighter.market.markets import LighterPerpMarket, LighterSpotMarket
from tribulnation.sdk.core import NotSupported

D = Decimal
TTL = timedelta(seconds=5)
UNCAPPED = D(2**56)
ETH, LIT, USDC = 1, 2, 3


def position(market: int = 1, *, size: str = '0', **fields: Any) -> dict[str, Any]:
  """A cross position entry at 10x, worth its size at a mark of 100."""
  qty = D(size)
  row: dict[str, Any] = {
    'market_id': market,
    'sign': -1 if qty < 0 else 1,
    'position': abs(qty),
    'position_value': abs(qty) * 100,
    'avg_entry_price': D(100),
    'liquidation_price': D(0),
    'initial_margin_fraction': D('10.00'),
    'margin_mode': 0,
    'allocated_margin': D(0),
    'unrealized_pnl': D(0),
  }
  return {**row, **fields}


def asset(asset_id: int, balance: str, **fields: Any) -> dict[str, Any]:
  """A balance: USDC counts as margin, other assets do not."""
  margin = asset_id == USDC
  row: dict[str, Any] = {
    'asset_id': asset_id,
    'margin_mode': 'enabled' if margin else 'disabled',
    'balance': D(0) if margin else D(balance),
    'margin_balance': D(balance) if margin else D(0),
    'locked_balance': D(0),
  }
  return {**row, **fields}


def unified(**fields: Any) -> dict[str, Any]:
  """A unified account: 1100 USDC of cross value, 1000 of it free, and 30 LIT."""
  row: dict[str, Any] = {
    'account_trading_mode': 1,
    'total_order_count': 0,
    'available_balance': D(1000),
    'cross_asset_value': D(1100),
    'cross_initial_margin_requirement': D(100),
    'cross_maintenance_margin_requirement': D(55),
    'positions': [position()],
    'assets': [asset(USDC, '1100'), asset(LIT, '30')],
  }
  return {**row, **fields}


def perp_detail(market: int = 1) -> dict[str, Any]:
  """A perpetual allowing 50x and orders worth up to 20 000."""
  return {
    'market_id': market,
    'status': 'active',
    'min_initial_margin_fraction': 200,
    'default_initial_margin_fraction': 1_000,
    'maintenance_margin_fraction': 120,
    'order_quote_limit': D(20_000),
    'market_config': {'market_margin_mode': 0, 'force_reduce_only': False},
  }


def spot_detail(market: int, base: int) -> dict[str, Any]:
  """A spot pair quoted in USDC."""
  return {
    'market_id': market,
    'status': 'active',
    'base_asset_id': base,
    'quote_asset_id': USDC,
    'order_quote_limit': D(20_000),
    'is_maker_fee_enabled': False,
    'is_taker_fee_enabled': False,
    'supported_price_decimals': 2,
    'supported_size_decimals': 4,
    'min_base_amount': D(0),
    'min_quote_amount': D(0),
  }


@dataclass
class Venue:
  """The client's transports, recording each request."""

  account: dict[str, Any] = field(default_factory=unified)
  perp: dict[str, Any] = field(default_factory=perp_detail)
  spot: dict[str, Any] = field(default_factory=lambda: spot_detail(2049, LIT))
  open_interest_limit: Decimal = UNCAPPED
  requests: list[str] = field(default_factory=list[str])
  subscribed: bool = False

  async def get(self, request: Any) -> dict[str, Any]:
    """`/account`."""
    self.requests.append('account')
    await asyncio.sleep(0)
    return {'accounts': [self.account]}

  async def details(self) -> dict[str, Any]:
    """`/orderBookDetails`."""
    self.requests.append('details')
    await asyncio.sleep(0)
    return {
      'order_book_details': [dict(self.perp), perp_detail(2)],
      'spot_order_book_details': [dict(self.spot), spot_detail(2048, ETH)],
    }

  def market_stats(self, selector: Any) -> StreamManager[Any, Any, Any]:
    """`market_stats/all`, refusing a second subscription as the connection does."""
    row = {
      'mark_price': D(100),
      'open_interest': D(1_000),
      'open_interest_limit': self.open_interest_limit,
    }

    async def connect() -> Stream[Any, Any, Any]:
      """Subscribe."""
      if self.subscribed:
        raise RuntimeError('Already subscribed')
      self.subscribed = True
      self.requests.append(f'stats/{selector}')

      async def frames() -> AsyncIterator[Any]:
        """The snapshot."""
        await asyncio.sleep(0.01)
        yield {'market_stats': {str(i): {**row, 'market_id': i} for i in (1, 2)}}

      async def unsubscribe():
        """Leave the channel."""
        await asyncio.sleep(0)
        self.subscribed = False

      return Stream(None, frames(), unsubscribe)

    return StreamManager(connect)

  def shared(self) -> Shared:
    """One account over these transports."""
    client = SimpleNamespace(
      account_index=7,
      api=SimpleNamespace(
        account=SimpleNamespace(get=self.get),
        markets=SimpleNamespace(order_book_details=self.details),
      ),
      streams=SimpleNamespace(market_stats=self.market_stats),
    )
    return Shared(client=cast(Lighter, client))


async def opened(venue: Venue) -> Shared:
  """The account with its market details loaded, as opening any market does."""
  shared = venue.shared()
  await shared.load_details()
  venue.requests.clear()
  return shared


async def perp(venue: Venue) -> LighterPerpMarket:
  """The perpetual."""
  return LighterPerpMarket(shared=await opened(venue), market_index=1)


async def spot(
  venue: Venue, market: int = 2049, base: int = LIT, quote: int = USDC
) -> LighterSpotMarket:
  """A spot pair, LIT/USDC by default."""
  return LighterSpotMarket(
    shared=await opened(venue), market_index=market, base_asset=base, quote_asset=quote
  )


async def test_perp_figures_when_flat():
  """1000 free at 10x opens 100 at the mark; beyond it, the loss is paid as well."""
  margin = await (await perp(Venue())).margin()
  assert margin.funding.collateral_id == 'lighter:spot:3'
  assert (margin.funding.equity, margin.funding.free_collateral) == (1100, 1000)
  assert (margin.leverage, margin.mark, margin.counted_position) == (10, 100, 0)
  assert margin.maintenance_ratio == D('0.05')
  assert margin.available_qty('buy', D(100), D(0)) == 100
  assert margin.available_qty('sell', D(100), D(0)) == 100
  assert margin.available_qty('buy', D(105), D(0)) == pytest.approx(D(1000) / D('15.5'))
  assert margin.available_qty('sell', D(95), D(0)) == pytest.approx(D(1000) / D(15))


async def test_perp_close_and_turn_around():
  """A long closes with nothing free; what is free opens the other side."""
  venue = Venue()
  venue.account['positions'] = [position(size='20')]
  market = await perp(venue)
  margin = await market.margin()
  assert margin.available_qty('sell', D(100), D(20)) == 120
  assert margin.available_qty('buy', D(100), D(20)) == 100
  venue.account['cross_asset_value'] = D(100)
  margin = await market.margin()
  assert margin.available_qty('sell', D(100), D(20)) == 20
  assert margin.available_qty('buy', D(100), D(20)) == 0


async def test_perp_does_not_count_an_isolated_positions_free_margin():
  """`available_balance` adds it; the cross figures leave it out."""
  venue = Venue()
  venue.account['available_balance'] = D(5000)
  venue.account['positions'] = [position(), position(2, margin_mode=1)]
  margin = await (await perp(venue)).margin()
  assert margin.funding.free_collateral == 1000


async def test_perp_limits():
  """The open-interest room both ways, and what one order may be worth, of which turning
  around first uses what it closes, at the highest price a buy may have."""
  venue = Venue()
  venue.account['cross_asset_value'] = D(100_000)
  market = await perp(venue)
  assert (await market.margin()).available_qty('buy', D(100), D(0)) == 200
  venue.account['positions'] = [position(size='-50')]
  margin = await market.margin()
  assert (margin.limits.long, margin.limits.short) == (14_750, 20_000)
  assert margin.available_qty('buy', D(105), D(-50)) * 105 <= 20_000
  venue.account['positions'] = [position(size='50')]
  margin = await market.margin()
  assert (margin.limits.long, margin.limits.short) == (20_000, 14_750)
  venue.open_interest_limit = D(4_000_000_000)
  margin = await market.margin()
  assert (margin.limits.long, margin.limits.short) == (3_000, 3_000)


async def test_perp_refuses_a_position_one_order_cannot_close():
  """Its closing part alone is worth more than one order may be."""
  venue = Venue()
  venue.account['positions'] = [position(size='190')]
  market = await perp(venue)
  await market.margin()
  venue.account['positions'] = [position(size='191')]
  with pytest.raises(NotSupported, match='one order'):
    await market.margin()


@pytest.mark.parametrize(
  ('fields', 'reason'),
  [
    ({'total_order_count': 1}, 'open orders'),
    ({'positions': [position(margin_mode=1)]}, 'isolated'),
    ({'cross_asset_value': D('99.99')}, 'initial margin'),
    (
      {'assets': [asset(ETH, '0', margin_mode='enabled', margin_balance=D(1))]},
      'other than USDC',
    ),
    ({'positions': [position(initial_margin_fraction=D('1.99'))]}, 'at most'),
  ],
)
async def test_perp_refuses_accounts(fields: dict[str, Any], reason: str):
  """Accounts whose figures do not say what a new order can use."""
  venue = Venue(account=unified(**fields))
  market = await perp(venue)
  with pytest.raises(NotSupported, match=reason):
    await market.margin()


async def test_perp_accepts_an_asset_that_backs_nothing():
  """One that may count as margin, but does not."""
  venue = Venue()
  venue.account['assets'] = [
    asset(USDC, '1100'),
    asset(ETH, '0', margin_mode='enabled'),
  ]
  assert (await (await perp(venue)).margin()).funding.free_collateral == 1000


@pytest.mark.parametrize(
  ('fields', 'reason'),
  [
    ({'status': 'inactive'}, 'every order'),
    ({'market_config': {'force_reduce_only': True}}, 'every order'),
    ({'market_config': {'market_margin_mode': 1}}, 'isolated'),
    ({'min_initial_margin_fraction': 2_000}, 'at most'),
  ],
)
async def test_perp_refuses_markets_as_they_are_now(
  fields: dict[str, Any], reason: str
):
  """What changed since the details were cached is noticed: they are read again."""
  venue = Venue()
  market = await perp(venue)
  venue.perp.update(fields)
  with pytest.raises(NotSupported, match=reason):
    await market.margin()


async def test_perp_refuses_a_default_leverage_that_was_lowered():
  """On a market never configured, `leverage()` may still say the default of before; the
  next snapshot has the new one."""
  venue = Venue(account=unified(positions=[]))
  market = await perp(venue)
  venue.perp['default_initial_margin_fraction'] = 2_000
  with pytest.raises(NotSupported, match='5x at most'):
    await market.margin()
  assert (await market.margin()).leverage == 5


async def test_the_collateral_id_follows_the_accounts_mode():
  """A switch to classic changes the pool that the same snapshot names."""
  venue = Venue()
  market = await perp(venue)
  assert (await market.margin()).funding.collateral_id == 'lighter:spot:3'
  venue.account['account_trading_mode'] = 0
  assert (await market.margin()).funding.collateral_id == 'lighter:perp'


@pytest.mark.parametrize('ttl', [None, TTL])
async def test_perp_requests(ttl: timedelta | None, monkeypatch: pytest.MonkeyPatch):
  """The account and the statistics once each, and the details once a minute."""
  now = [1000.0]
  monkeypatch.setattr(asyncio.get_running_loop(), 'time', lambda: now[0])
  venue = Venue()
  monkeypatch.setattr(asyncio, 'sleep', no_sleep(asyncio.sleep))
  market = await perp(venue)
  await market.margin(ttl=ttl)
  assert venue.requests[0] == 'account'
  assert sorted(venue.requests) == ['account', 'details', 'stats/all']
  venue.requests.clear()
  now[0] += 10
  await market.margin(ttl=ttl)
  assert sorted(venue.requests) == ['account', 'stats/all']
  venue.requests.clear()
  now[0] += DETAILS_TTL.total_seconds()
  await market.margin(ttl=ttl)
  assert sorted(venue.requests) == ['account', 'details', 'stats/all']


def no_sleep(sleep: Any) -> Any:
  """`asyncio.sleep` that only yields, for a loop whose clock is stopped."""

  async def pause(_: float):
    """Yield once."""
    await sleep(0)

  return pause


async def test_markets_share_the_requests_of_one_ttl():
  """Perpetuals and spot of one account send no more than one perpetual; without a `ttl`
  each reads the account and the statistics for itself, in turn."""
  venue = Venue()
  shared = await opened(venue)
  markets = [LighterPerpMarket(shared=shared, market_index=i) for i in (1, 2)]
  pair = LighterSpotMarket(
    shared=shared, market_index=2049, base_asset=LIT, quote_asset=USDC
  )
  await asyncio.gather(*(m.margin(ttl=TTL) for m in (*markets, pair)))
  assert sorted(venue.requests) == ['account', 'details', 'stats/all']
  venue.requests.clear()
  await asyncio.gather(*(m.margin() for m in markets))
  assert sorted(venue.requests) == ['account', 'account', 'stats/all', 'stats/all']


@pytest.mark.parametrize('ttl', [None, TTL])
async def test_a_snapshot_waits_for_the_subscription_of_an_older_read(
  ttl: timedelta | None,
):
  """A `margin()` needs statistics asked for after its position. While older ones are in
  flight it waits for the channel, which refuses a second subscription."""
  venue = Venue()
  market = await perp(venue)
  older = asyncio.create_task(stats.perp_snapshot(market.shared, 'all', ttl=TTL))
  await asyncio.sleep(0.001)
  assert venue.requests == ['stats/all']
  await market.margin(ttl=ttl)
  await older
  assert venue.requests.count('stats/all') == 2


async def test_spot_figures():
  """A buy spends the free USDC; a sell what is held, up to the caller's position."""
  margin = await (await spot(Venue())).margin()
  assert (margin.base.collateral_id, margin.quote.collateral_id) == (
    'lighter:spot:2',
    'lighter:spot:3',
  )
  assert (margin.quote.equity, margin.quote.free_collateral) == (1100, 1000)
  assert margin.available_qty('buy', D(2), D(0)) == 500
  assert margin.available_qty('sell', D(2), D(10)) == 10
  assert margin.available_qty('sell', D(2), D(50)) == 30


@pytest.mark.parametrize(
  ('fields', 'free'),
  [
    ({'available_balance': D(400)}, 400),
    ({'available_balance': D(5000), 'cross_asset_value': D(500)}, 400),
    ({'available_balance': D(5000), 'cross_asset_value': D(5000)}, 1100),
    ({'assets': [asset(USDC, '1100', locked_balance=D(300))]}, 700),
    ({'cross_asset_value': D(50)}, 0),
  ],
)
async def test_spot_spends_the_least_of_the_usdc_figures(fields: Any, free: int):
  """Unrealized profit and isolated positions' free margin do not buy."""
  margin = await (await spot(Venue(account=unified(**fields)))).margin()
  assert margin.quote.free_collateral == free


async def test_spot_buy_is_worth_at_most_the_order_cap():
  """`order_quote_limit` bounds one order."""
  venue = Venue()
  venue.spot['order_quote_limit'] = D(600)
  margin = await (await spot(venue)).margin()
  assert margin.quote.free_collateral == 600


async def test_spot_refuses_an_asset_that_also_backs_perpetuals():
  """`balances()` gives such an asset the account's free USDC as its free quantity, so
  `margin()` refuses the pair, whichever side it is on."""
  row = asset(ETH, '0', margin_mode='enabled', margin_balance=D(2))
  venue = Venue(account=unified(assets=[asset(USDC, '1100'), row]))
  with pytest.raises(NotSupported, match='also counts for perpetuals'):
    await (await spot(venue, 2048, ETH)).margin()
  with pytest.raises(NotSupported, match='also counts for perpetuals'):
    await (await spot(venue, 2048, LIT, ETH)).margin()
  row['margin_mode'] = 'priced_only'
  with pytest.raises(NotSupported, match='also counts for perpetuals'):
    await (await spot(venue, 2048, ETH)).margin()


@pytest.mark.parametrize(
  ('fields', 'reason'),
  [({'total_order_count': 1}, 'open orders'), ({'account_trading_mode': 0}, 'classic')],
)
async def test_spot_refuses_accounts(fields: dict[str, Any], reason: str):
  """Open orders may hold perpetual margin; classic balances are not read."""
  market = await spot(Venue(account=unified(**fields)))
  with pytest.raises(NotSupported, match=reason):
    await market.margin()


async def test_spot_refuses_a_market_that_became_inactive():
  """The details are read again."""
  venue = Venue()
  market = await spot(venue)
  venue.spot['status'] = 'inactive'
  with pytest.raises(NotSupported, match='take orders'):
    await market.margin()


async def test_spot_requests():
  """The account, and the details once a minute."""
  venue = Venue()
  market = await spot(venue)
  await market.margin()
  assert sorted(venue.requests) == ['account', 'details']
  await market.margin()
  assert sorted(venue.requests) == ['account', 'account', 'details']


async def test_balances_are_unchanged():
  """`balances()` still says what the venue's available balance does."""
  venue = Venue(account=unified(available_balance=D(5000)))
  balances = await (await spot(venue)).balances()
  assert (balances.base.free, balances.quote.free) == (30, 5000)
