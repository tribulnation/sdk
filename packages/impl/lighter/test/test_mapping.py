"""Venue-row mappings, checked against figures observed on testnet."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from typing_extensions import Any, cast

import pytest
from typed_lighter import Lighter
from typed_lighter.api.account.get import DetailedAccount
from typed_lighter.api.markets.order_book_details import PerpsOrderBookDetail
from typed_lighter.schemas import AccountPosition, SimpleOrder, Trade as TradeRow

from tribulnation.lighter.core import ClientIndexes, Shared
from tribulnation.lighter.market import account, books, history
from tribulnation.lighter.market.markets import LighterPerpMarket
from tribulnation.lighter.market.common import Side, parse_trades
from tribulnation.sdk.core import ApiError
from tribulnation.sdk.market import Balance, Trade

ACCOUNT = 476
TIME = datetime(2026, 9, 25, 13, 0, tzinfo=timezone.utc)


def trade(**fields: Any) -> TradeRow:
  """A trade row with the fields the mappings read."""
  row: dict[str, Any] = {
    'trade_id_str': '1',
    'market_id': 4098,
    'timestamp': TIME,
    'size': Decimal('0.0050'),
    'price': Decimal('2500.00'),
    'usd_amount': Decimal('12.500000'),
    'ask_client_id_str': '1759000000000001',
    'bid_client_id_str': '0',
  }
  row.update(fields)
  return cast(TradeRow, row)


def test_perp_taker_fee_is_the_tick_on_usdc_notional():
  """A premium taker fill (280 ppm) matched the account's USDC balance change exactly."""
  row = trade(
    market_id=4095,
    usd_amount=Decimal('27.193100'),
    price=Decimal('2719.31'),
    size=Decimal('0.0100'),
    ask_account_id=279,
    bid_account_id=ACCOUNT,
    is_maker_ask=True,
    taker_fee=280,
  )
  [fill] = parse_trades(row, ACCOUNT, history.perp_fee)
  assert fill.fee is not None
  assert fill.fee.asset == '3' and fill.fee.amount == Decimal('0.007614068')
  assert fill.qty == Decimal('0.0100') and not fill.maker


def test_order_id_is_the_accounts_side_client_index():
  """Fills carry the SDK order id (the side's `client_order_index`), not `order_index`,
  and no client order id: the venue has no field for the caller's."""
  sell = trade(ask_account_id=ACCOUNT, bid_account_id=9, is_maker_ask=True)
  buy = trade(
    ask_account_id=9,
    bid_account_id=ACCOUNT,
    is_maker_ask=True,
    bid_client_id_str='1759000000000002',
  )
  [sold] = parse_trades(sell, ACCOUNT, history.perp_fee)
  [bought] = parse_trades(buy, ACCOUNT, history.perp_fee)
  assert sold.order_id == '1759000000000001'
  assert bought.order_id == '1759000000000002'
  assert sold.client_order_id is None


def test_fills_of_orders_without_a_client_index_name_no_order():
  """Index 0 marks an order placed outside the SDK; many share it, so it names none."""
  buy = trade(ask_account_id=9, bid_account_id=ACCOUNT, is_maker_ask=True)
  [fill] = parse_trades(buy, ACCOUNT, history.perp_fee)
  assert fill.order_id is None


def spot_fee(t: TradeRow, side: Side) -> Trade.Fee:
  """ETH/USDC: base asset 1, quote asset 3."""
  return history.spot_fee(lambda _: 1, lambda _: 3)(t, side)


def test_spot_sell_pays_in_the_quote_asset():
  """Selling delivers USDC, so the fee is the tick on the quote amount."""
  row = trade(
    ask_account_id=ACCOUNT, bid_account_id=9, is_maker_ask=False, taker_fee=280
  )
  fee = spot_fee(row, 'ask')
  assert (fee.asset, fee.amount) == ('3', Decimal('0.0035'))
  [fill] = parse_trades(row, ACCOUNT, spot_fee)
  assert fill.qty == Decimal('-0.0050') and fill.fee == fee


def test_spot_maker_buy_pays_in_the_base_asset():
  """Buying delivers ETH, so the fee is the tick on the base size."""
  row = trade(
    ask_account_id=9, bid_account_id=ACCOUNT, is_maker_ask=False, maker_fee=40
  )
  fee = spot_fee(row, 'bid')
  assert (fee.asset, fee.amount) == ('1', Decimal('2.000E-7'))
  [fill] = parse_trades(row, ACCOUNT, spot_fee)
  assert fill.maker


def test_absent_fee_tick_is_zero():
  """The venue omits zero fee fields."""
  row = trade(ask_account_id=ACCOUNT, bid_account_id=9, is_maker_ask=True)
  assert spot_fee(row, 'ask').amount == 0


def test_self_trade_is_a_sell_and_a_buy_that_net_to_zero():
  """An order crossing the account's own resting order is both of its fills: each
  leg keeps its order, maker flag and fee, and a distinct id."""
  row = trade(
    ask_account_id=ACCOUNT,
    bid_account_id=ACCOUNT,
    is_maker_ask=True,
    bid_client_id_str='1759000000000002',
    maker_fee=40,
    taker_fee=280,
  )
  sold, bought = parse_trades(row, ACCOUNT, history.perp_fee)
  assert sold.qty + bought.qty == 0 and sold.qty == Decimal('-0.0050')
  assert (sold.id, bought.id) == ('1:ask', '1:bid')
  assert (sold.order_id, bought.order_id) == ('1759000000000001', '1759000000000002')
  assert sold.maker and not bought.maker
  assert sold.fee is not None and bought.fee is not None
  assert (sold.fee.amount, bought.fee.amount) == (
    Decimal('0.000500'),
    Decimal('0.003500'),
  )


def test_spot_self_trade_legs_pay_in_their_received_assets():
  """The sell leg receives USDC and the buy leg ETH, so their fees differ in asset."""
  row = trade(
    ask_account_id=ACCOUNT,
    bid_account_id=ACCOUNT,
    is_maker_ask=False,
    maker_fee=40,
    taker_fee=280,
  )
  sold, bought = parse_trades(row, ACCOUNT, spot_fee)
  assert sold.fee is not None and bought.fee is not None
  assert (sold.fee.asset, sold.fee.amount) == ('3', Decimal('0.0035'))
  assert (bought.fee.asset, bought.fee.amount) == ('1', Decimal('2.000E-7'))


def test_trade_of_other_accounts_has_no_fill_and_warns(
  caplog: pytest.LogCaptureFixture,
):
  """A row neither side of which is the account yields nothing, but not silently."""
  row = trade(ask_account_id=8, bid_account_id=9, is_maker_ask=True)
  with caplog.at_level('WARNING'):
    assert parse_trades(row, ACCOUNT, history.perp_fee) == []
  assert 'neither of them account 476' in caplog.text


def order(price: str, qty: str) -> SimpleOrder:
  """A resting order."""
  return cast(
    SimpleOrder, {'price': Decimal(price), 'remaining_base_amount': Decimal(qty)}
  )


def test_book_levels_sum_orders_and_drop_a_full_sides_last_level():
  """A side at the request limit may be missing orders at its last price."""
  orders = [order('10', '1'), order('10', '2'), order('9', '1')]
  assert [(e.price, e.qty) for e in books.aggregate(orders, full=False)] == [
    (Decimal(10), Decimal(3)),
    (Decimal(9), Decimal(1)),
  ]
  assert len(books.aggregate(orders, full=True)) == 1


def position(**fields: Any) -> AccountPosition:
  """A position entry."""
  row: dict[str, Any] = {
    'market_id': 4095,
    'sign': 1,
    'position': Decimal('0.0200'),
    'avg_entry_price': Decimal('2715.43'),
    'position_value': Decimal('54.279200'),
    'unrealized_pnl': Decimal('0.007500'),
    'liquidation_price': Decimal('0'),
    'initial_margin_fraction': Decimal('10.00'),
    'margin_mode': 1,
    'allocated_margin': Decimal('25.465340'),
  }
  row.update(fields)
  return cast(AccountPosition, row)


def detailed(**fields: Any) -> DetailedAccount:
  """An account with the fields the collateral mappings read."""
  row: dict[str, Any] = {
    'account_trading_mode': 1,
    'available_balance': Decimal('3977.094662'),
    'cross_asset_value': Decimal('3957.086742'),
    'cross_initial_margin_requirement': Decimal('0'),
    'cross_maintenance_margin_requirement': Decimal('0'),
    'total_order_count': 0,
    'positions': [position()],
    'assets': [],
  }
  row.update(fields)
  return cast(DetailedAccount, row)


DETAIL = cast(
  PerpsOrderBookDetail,
  {'maintenance_margin_fraction': 120, 'default_initial_margin_fraction': 500},
)


def test_isolated_bucket_from_allocated_margin_and_fractions():
  """Equity is allocation plus uPnL; requirements are the fractions of position value."""
  bucket = account.isolated_bucket(position(), DETAIL)
  assert bucket.margin_mode == 'isolated'
  assert bucket.equity == Decimal('25.472840')
  assert bucket.initial_margin == Decimal('5.42792')
  assert bucket.maintenance_margin == Decimal('0.6513504')
  assert bucket.free_collateral == bucket.equity - bucket.initial_margin


def test_cross_free_excludes_isolated_free_margin():
  """`available_balance` adds isolated free margin; the cross bucket must not."""
  bucket = account.cross_bucket(detailed(), Decimal(1))
  assert bucket.free_collateral == Decimal('3957.086742')
  assert bucket.leverage == 0


def test_leverage_is_the_configured_initial_margin_fraction():
  """The position's 10% fraction is 10x; a never-configured market uses the default
  fixed-point fraction (500 = 5%, 20x)."""
  acct = detailed()
  assert account.perp_leverage(acct, 4095, DETAIL) == 10
  assert account.perp_leverage(acct, 4096, DETAIL) == 20
  assert str(account.perp_leverage(acct, 4095, DETAIL)) == '10'


def test_leverage_ignores_an_unset_fraction():
  """A zero fraction is no setting, never a division by zero."""
  acct = detailed(positions=[position(initial_margin_fraction=Decimal('0'))])
  assert account.perp_leverage(acct, 4095, DETAIL) == 20


def ratios(asset_id: int, loan_to_value: str, threshold: str) -> dict[str, Any]:
  """One asset's collateral ratios."""
  return {
    'asset_id': asset_id,
    'loan_to_value': Decimal(loan_to_value),
    'liquidation_threshold': Decimal(threshold),
  }


RATIOS = AsyncMock(
  return_value={
    'asset_details': [
      ratios(1, '0.8', '0.9'),
      ratios(2, '0', '0'),
      ratios(3, '1', '1'),
      ratios(14, '0.7', '0.85'),
    ]
  }
)
"""`assetDetails`, as on mainnet."""


def perp_market(*accounts: DetailedAccount) -> tuple[LighterPerpMarket, AsyncMock]:
  """Market 4095 over a stub client returning one account per `account.get` call."""
  get = AsyncMock(side_effect=[{'accounts': [a]} for a in accounts])
  details = AsyncMock(
    return_value={
      'order_book_details': [{'market_id': 4095, **DETAIL}],
      'spot_order_book_details': [],
    }
  )
  client = SimpleNamespace(
    account_index=ACCOUNT,
    api=SimpleNamespace(
      account=SimpleNamespace(get=get),
      markets=SimpleNamespace(order_book_details=details, asset_details=RATIOS),
    ),
  )
  shared = Shared(client=cast(Lighter, client))
  return LighterPerpMarket(shared=shared, market_index=4095), get


async def test_market_leverage_reuses_the_account_read_for_its_ttl():
  """A `ttl` reuses one account read; `None` reads again and sees a changed setting
  (10% to 4%: 25x)."""
  changed = detailed(positions=[position(initial_margin_fraction=Decimal('4.00'))])
  market, get = perp_market(detailed(), changed)
  assert await market.leverage(ttl=timedelta(minutes=1)) == 10
  assert await market.leverage(ttl=timedelta(minutes=1)) == 10
  assert get.await_count == 1
  assert await market.leverage() == 25
  assert get.await_count == 2


async def test_available_notional_is_free_cross_collateral_times_leverage():
  """Kept over the SDK default: an isolated market still opens from cross collateral.
  Collateral and leverage come from one account read, even a fresh one."""
  market, get = perp_market(detailed(), detailed())
  assert await market.available_notional() == Decimal('39570.86742')
  assert get.await_count == 1
  assert (await market.perp_collateral()).margin_mode == 'isolated'


def test_perp_position_is_signed():
  """`position` is unsigned beside `sign`."""
  acct = detailed(positions=[position(sign=-1)])
  assert account.perp_position(acct, 4095).size == Decimal('-0.0200')
  assert account.perp_position(acct, 1).size == 0


@pytest.mark.parametrize(
  ('fields', 'liquidation'),
  [
    (
      {'sign': -1, 'liquidation_price': Decimal('180804.67703006903')},
      '180804.67703006903',
    ),
    ({'sign': 1, 'liquidation_price': Decimal('0')}, None),
    ({'position': Decimal('0.0000'), 'liquidation_price': Decimal('0')}, None),
  ],
  ids=['cross-short', 'cross-long-covered', 'flat'],
)
def test_perp_position_reads_the_liquidation_price(
  fields: dict[str, Any], liquidation: str | None
):
  """`liquidation_price` passes through; the `0` the venue writes on flat entries and
  covered cross longs is `None` (values from typed-lighter's mainnet account example 03)."""
  acct = detailed(positions=[position(margin_mode=0, **fields)])
  expected = Decimal(liquidation) if liquidation is not None else None
  assert account.perp_position(acct, 4095).liquidation_price == expected
  assert account.perp_position(acct, 1).liquidation_price is None


def usdc(**fields: Any) -> dict[str, Any]:
  """A USDC balance row."""
  row: dict[str, Any] = {
    'asset_id': 3,
    'balance': Decimal('0'),
    'locked_balance': Decimal('24'),
    'margin_mode': 'enabled',
    'margin_balance': Decimal('3987.38'),
  }
  row.update(fields)
  return row


def coin(asset_id: int = 1, **fields: Any) -> dict[str, Any]:
  """A balance row of a coin enabled as margin."""
  return usdc(
    asset_id=asset_id, locked_balance=Decimal(0), margin_balance=Decimal(1), **fields
  )


@pytest.mark.parametrize(
  ('coins', 'free'),
  [([coin()], '650'), ([coin(), coin(14)], '591.1764705882352941176470588')],
  ids=['eth', 'eth-and-weeth'],
)
async def test_coins_count_at_their_loan_to_value_for_new_orders(
  coins: list[dict[str, Any]], free: str
):
  """Of 1,010 cross equity, 100 is USDC, 10 profit and 900 coins at the liquidation
  threshold. 1,000 of ETH at 90% is worth 800 to an order at 80%."""
  acct = detailed(
    cross_asset_value=Decimal(1010),
    cross_initial_margin_requirement=Decimal(260),
    positions=[
      position(margin_mode=0, unrealized_pnl=Decimal(10)),
      position(market_id=7),
    ],
    assets=[usdc(margin_balance=Decimal(100)), *coins],
  )
  market, _ = perp_market(acct, acct)
  RATIOS.reset_mock()
  bucket = await market.perp_collateral()
  assert bucket.equity == 1010
  assert bucket.free_collateral == pytest.approx(Decimal(free))
  assert await market.available_notional() == pytest.approx(Decimal(free) * 10)
  assert RATIOS.await_count == 1


async def test_ratios_are_read_for_coins_used_as_margin_only():
  """USDC, a coin not enabled and one not put up as margin need none; a coin without ratios
  raises, never counted in full."""
  spare = coin()
  spare['margin_balance'] = Decimal(0)
  other = coin(5)
  other['margin_mode'] = 'disabled'
  market, _ = perp_market()
  RATIOS.reset_mock()
  assert await market.shared.order_share(detailed(assets=[usdc(), spare, other])) == 1
  assert RATIOS.await_count == 0
  for unknown in (2, 99):
    with pytest.raises(ApiError):
      await market.shared.order_share(detailed(assets=[coin(unknown)]))


def test_unified_margin_balance_is_available_balance_net_of_locks():
  """Spot locks are not reflected in `available_balance`."""
  acct = detailed(available_balance=Decimal('3987.38'), assets=[usdc()])
  assert account.spot_balance(acct, 3) == Balance(
    total=Decimal('3987.38'), free=Decimal('3963.38')
  )


@pytest.mark.parametrize(
  ('available', 'pnl', 'initial', 'free'),
  [
    ('5000', '100', '0', '3963.38'),
    ('3000', '0', '987.38', '2976'),
    ('3500', '0', '987.38', '2976'),
    ('1000', '0', '0', '976'),
    ('0', '-10', '4000', '0'),
  ],
  ids=['profit', 'margin', 'isolated or coins', 'available', 'short'],
)
def test_free_usdc_is_what_cross_positions_leave(
  available: str, pnl: str, initial: str, free: str
):
  """`available_balance` also counts profit, isolated positions' free margin and other
  margin assets: none of it is USDC that a spot order can surely spend."""
  acct = detailed(
    available_balance=Decimal(available),
    cross_initial_margin_requirement=Decimal(initial),
    positions=[position(margin_mode=0, unrealized_pnl=Decimal(pnl)), position()],
    assets=[usdc()],
  )
  assert account.spot_balance(acct, 3).free == Decimal(free)


@pytest.mark.parametrize(
  ('fields', 'free'),
  [
    ({}, '1.5'),
    ({'cross_initial_margin_requirement': Decimal('3963.38')}, '1.5'),
    ({'cross_initial_margin_requirement': Decimal('3963.39')}, '0'),
    ({'total_order_count': 1}, '0'),
  ],
  ids=['flat', 'usdc covers', 'usdc short', 'an order rests'],
)
def test_a_coin_enabled_as_margin_is_free_only_if_perps_need_none(
  fields: dict[str, Any], free: str
):
  """ETH as margin counts ETH, never the account's USDC figure."""
  eth = usdc(
    asset_id=1,
    balance=Decimal('0.25'),
    margin_balance=Decimal('1.75'),
    locked_balance=Decimal('0.5'),
  )
  acct = detailed(assets=[usdc(), eth], **fields)
  assert account.spot_balance(acct, 1) == Balance(total=Decimal(2), free=Decimal(free))


@pytest.mark.parametrize(
  ('mode', 'pnl', 'free'), [(0, '-1', '0'), (0, '1', '2'), (1, '-1', '2')]
)
def test_cross_pnl_counts_towards_what_usdc_covers(mode: int, pnl: str, free: str):
  """A cross loss can make the coin needed; an isolated position has its own margin."""
  eth = usdc(asset_id=1, margin_balance=Decimal(2), locked_balance=Decimal(0))
  acct = detailed(
    assets=[usdc(), eth],
    positions=[position(margin_mode=mode, unrealized_pnl=Decimal(pnl))],
    cross_initial_margin_requirement=Decimal('3963.38'),
  )
  assert account.spot_balance(acct, 1).free == Decimal(free)


def test_spot_only_assets_are_their_balance_net_of_locks():
  """An asset outside margin is its own spot balance; one never held is zero."""
  eth = usdc(asset_id=1, balance=Decimal(2), locked_balance=Decimal('0.5'))
  eth['margin_mode'] = 'disabled'
  acct = detailed(assets=[eth])
  assert account.spot_balance(acct, 1) == Balance(total=Decimal(2), free=Decimal('1.5'))
  assert account.spot_balance(acct, 9) == Balance(total=Decimal(0), free=Decimal(0))


def test_classic_accounts_are_unsupported_for_spot_balances():
  """Spot balances are qualified for unified accounts only: classic accounts are a
  declared gap, not a venue error."""
  with pytest.raises(NotImplementedError, match='unified accounts only'):
    account.spot_balance(detailed(account_trading_mode=0, assets=[usdc()]), 3)


@pytest.mark.parametrize(
  ('mode', 'expected'), [(1, 'lt:spot:3'), (0, 'lt:perp')], ids=['unified', 'classic']
)
async def test_perp_collateral_id_follows_the_trading_mode(mode: int, expected: str):
  """Unified accounts margin perps with spot USDC, so they share its ID; classic
  accounts have a separate pool. The mode is read once (ADR 0051)."""
  shared = Shared(client=cast(Lighter, SimpleNamespace()), account_id='lt')
  read = AsyncMock(return_value=detailed(account_trading_mode=mode))
  object.__setattr__(shared, 'account', read)
  object.__setattr__(shared, 'account_index', AsyncMock(return_value=7))
  market = LighterPerpMarket(shared=shared, market_index=1)
  assert await market.collateral_id() == expected
  assert await LighterPerpMarket(shared=shared, market_index=0).collateral_id() == (
    expected
  )
  assert read.await_count == 1


def test_grid_start_rounds_up_to_the_interval():
  """Candles opening at or after the grid point are those at or after `start`."""
  width = history.candle_width('1h')
  assert history.grid_start(TIME, width) == TIME
  assert history.grid_start(TIME.replace(minute=1), width) == TIME.replace(hour=14)


def test_client_indexes_are_unique_under_bursts():
  """Placements in the same microsecond still get distinct, increasing indexes."""
  indexes = ClientIndexes()
  batch = [indexes.next() for _ in range(1000)]
  assert batch == sorted(set(batch)) and max(batch) < 2**48
