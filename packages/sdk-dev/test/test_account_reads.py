"""Account modes and account-read checks, exercised with fakes and no network."""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from sdk_dev.integration.accounts import account_mode
from sdk_dev.integration.market import account as reads
from sdk_dev.integration.market.account import AccountCheckError, AccountResults
from sdk_dev.support import AccountMode
from tribulnation.sdk.impl.accounts import (
  Aster,
  Binance,
  Dydx,
  Grvt,
  Hyperliquid,
  Kucoin,
  Lighter,
  Pacifica,
  Phoenix,
  Risex,
  Evedex,
  GTrade,
  GMX,
)
from tribulnation.sdk.market import (
  Balance,
  Collateral,
  Fees,
  FundingPayment,
  OrderState,
  PerpCollateral,
  PerpPosition,
  Position,
  RemainingPositionLimit,
  Rules,
  SpotBalances,
  Trade,
)

END = datetime(2026, 10, 8, tzinfo=timezone.utc)
START = END - timedelta(days=30)
SECRET = Decimal('987654.321')
"""A recognizable account value that must never appear in a failure message."""


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch):
  """Remove every credential variable the derived modes could read."""
  for name in (
    'LIGHTER_API_PRIVATE_KEY',
    'LIGHTER_AUTH_TOKEN',
    'LIGHTER_ADDRESS',
    'LIGHTER_ACCOUNT_INDEX',
    'LIGHTER_API_KEY_INDEX',
    'ASTER_USER',
    'ASTER_SIGNER_PRIVATE_KEY',
    'HYPERLIQUID_ADDRESS',
    'HYPERLIQUID_PRIVATE_KEY',
    'BINANCE_API_KEY',
    'BINANCE_SECRET_KEY',
    'GRVT_API_KEY',
    'GRVT_PRIVATE_KEY',
    'RISEX_ADDRESS',
    'RISEX_ACCOUNT_KEY',
    'RISEX_SIGNER_KEY',
    'PACIFICA_ADDRESS',
    'PACIFICA_PRIVATE_KEY',
    'PHOENIX_ADDRESS',
    'PHOENIX_PRIVATE_KEY',
    'PHOENIX_RPC_URL',
    'EVEDEX_API_KEY',
    'EVEDEX_PRIVATE_KEY',
    'GTRADE_ADDRESS',
    'GTRADE_AGENT_PRIVATE_KEY',
    'GTRADE_API_KEY',
    'GTRADE_RPC_URL',
    'GMX_ADDRESS',
    'GMX_PRIVATE_KEY',
    'GMX_RPC_URL',
  ):
    monkeypatch.delenv(name, raising=False)
  return monkeypatch


def test_declared_modes_ignore_the_environment(clean_env: pytest.MonkeyPatch):
  """The tracked configuration's mode is a property of its fields alone."""
  assert account_mode(Binance(), resolve=False) == 'private'
  assert account_mode(Binance(public=True), resolve=False) == 'public'
  assert account_mode(Hyperliquid(address='', public=True), resolve=False) == 'public'
  assert account_mode(Hyperliquid(public=True), resolve=False) == 'address'
  assert (
    account_mode(Hyperliquid(address='$X', public=True), resolve=False) == 'address'
  )
  assert account_mode(Dydx(address='$X', public=True), resolve=False) == 'address'
  assert account_mode(Lighter(auth_token='$T'), resolve=False) == 'token'
  assert account_mode(Lighter(), resolve=False) == 'private'
  assert account_mode(Lighter(address='$A', public=True), resolve=False) == 'address'
  assert account_mode(Aster(), resolve=False) == 'private'
  assert account_mode(Aster(public=True), resolve=False) == 'public'


def test_risex_address_reads_and_keys_trade(clean_env: pytest.MonkeyPatch):
  """A RISEx address alone serves the public account reads; a key adds logins and
  signing."""
  assert account_mode(Risex(address='$A', public=True), resolve=False) == 'address'
  assert account_mode(Risex(address='0xA'), resolve=False) == 'address'
  assert account_mode(Risex(), resolve=False) == 'private'
  assert account_mode(Risex(signer_key='$K', address='$A'), resolve=False) == 'private'
  assert account_mode(Risex(public=True), resolve=False) == 'public'
  assert account_mode(Risex(public=True)) == 'public'
  clean_env.setenv('RISEX_ADDRESS', '0x33de260b080a60217127795f33bFBa7296D5c53c')
  assert account_mode(Risex(public=True)) == 'address'
  clean_env.setenv('RISEX_SIGNER_KEY', '0x' + '1' * 64)
  assert account_mode(Risex()) == 'private'


def test_pacifica_address_reads_and_the_key_trades(clean_env: pytest.MonkeyPatch):
  """A Pacifica address alone serves the public account reads; a private key trades."""
  assert account_mode(Pacifica(address='$A', public=True), resolve=False) == 'address'
  assert account_mode(Pacifica(address='A'), resolve=False) == 'address'
  assert account_mode(Pacifica(), resolve=False) == 'private'
  keyed = Pacifica(address='$A', private_key='$K')
  assert account_mode(keyed, resolve=False) == 'private'
  assert account_mode(Pacifica(public=True)) == 'public'
  clean_env.setenv('PACIFICA_ADDRESS', 'address')
  assert account_mode(Pacifica(public=True)) == 'address'
  clean_env.setenv('PACIFICA_PRIVATE_KEY', 'key')
  assert account_mode(Pacifica()) == 'private'


def test_phoenix_address_reads_and_the_key_trades(clean_env: pytest.MonkeyPatch):
  """A Phoenix address alone serves the public account reads; a private key trades."""
  assert account_mode(Phoenix(address='$A', public=True), resolve=False) == 'address'
  assert account_mode(Phoenix(address='A'), resolve=False) == 'address'
  assert account_mode(Phoenix(), resolve=False) == 'private'
  keyed = Phoenix(address='$A', private_key='$K')
  assert account_mode(keyed, resolve=False) == 'private'
  assert account_mode(Phoenix(public=True)) == 'public'
  clean_env.setenv('PHOENIX_ADDRESS', 'address')
  assert account_mode(Phoenix(public=True)) == 'address'
  clean_env.setenv('PHOENIX_PRIVATE_KEY', 'key')
  assert account_mode(Phoenix()) == 'private'


def test_evedex_api_key_reads_and_the_wallet_trades(clean_env: pytest.MonkeyPatch):
  """An EVEDEX API key alone serves every account read, a read-only token's role; the
  wallet's private key adds trading."""
  assert account_mode(Evedex(api_key='$K'), resolve=False) == 'token'
  assert account_mode(Evedex(), resolve=False) == 'private'
  keyed = Evedex(api_key='$K', private_key='$P')
  assert account_mode(keyed, resolve=False) == 'private'
  assert account_mode(Evedex(public=True)) == 'public'
  clean_env.setenv('EVEDEX_API_KEY', 'key')
  assert account_mode(Evedex()) == 'token'
  clean_env.setenv('EVEDEX_PRIVATE_KEY', '0x' + '1' * 64)
  assert account_mode(Evedex()) == 'private'


def test_gtrade_modes_follow_the_strongest_credential(clean_env: pytest.MonkeyPatch):
  """An address alone reads public fills, an API key the account, an agent key trades."""
  assert account_mode(GTrade(public=True)) == 'public'
  assert account_mode(GTrade(public=True, address='0xT')) == 'address'
  assert account_mode(GTrade(address='$T', api_key='$K'), resolve=False) == 'token'
  assert account_mode(GTrade(), resolve=False) == 'private'
  clean_env.setenv('GTRADE_ADDRESS', '0xT')
  clean_env.setenv('GTRADE_API_KEY', 'key')
  assert account_mode(GTrade()) == 'token'
  clean_env.setenv('GTRADE_AGENT_PRIVATE_KEY', '0x' + '1' * 64)
  assert account_mode(GTrade()) == 'private'


def test_gmx_address_reads_and_the_key_trades(clean_env: pytest.MonkeyPatch):
  """A GMX address alone serves every account read; the wallet's key trades."""
  assert account_mode(GMX(public=True)) == 'public'
  assert account_mode(GMX(address='$A'), resolve=False) == 'address'
  assert account_mode(GMX(), resolve=False) == 'private'
  clean_env.setenv('GMX_ADDRESS', '0xA')
  assert account_mode(GMX(public=True)) == 'address'
  clean_env.setenv('GMX_PRIVATE_KEY', '0x' + '1' * 64)
  assert account_mode(GMX(public=True)) == 'address'
  assert account_mode(GMX()) == 'private'


def test_grvt_api_key_reads_as_a_token(clean_env: pytest.MonkeyPatch):
  """A GRVT API key alone serves every account read, a read-only token's role; its
  signer key adds trading."""
  assert account_mode(Grvt(), resolve=False) == 'token'
  assert account_mode(Grvt(private_key='$K'), resolve=False) == 'private'
  assert account_mode(Grvt(public=True), resolve=False) == 'public'
  assert account_mode(Grvt(api_key='$K', public=True), resolve=False) == 'token'
  assert account_mode(Grvt()) == 'public'
  clean_env.setenv('GRVT_API_KEY', 'k')
  assert account_mode(Grvt()) == 'token'
  assert account_mode(Grvt(public=True)) == 'token'
  clean_env.setenv('GRVT_PRIVATE_KEY', '0xkey')
  assert account_mode(Grvt()) == 'private'


def test_resolved_modes_reflect_what_the_client_receives(clean_env: pytest.MonkeyPatch):
  """Missing variables lower the mode; present ones raise it as the client would."""
  assert account_mode(Binance()) == 'public'
  clean_env.setenv('BINANCE_API_KEY', 'k')
  clean_env.setenv('BINANCE_SECRET_KEY', 's')
  assert account_mode(Binance()) == 'private'
  assert account_mode(Kucoin(public=True)) == 'public'
  hl = Hyperliquid(address='$HYPERLIQUID_ADDRESS', public=True)
  assert account_mode(hl) == 'public'
  clean_env.setenv('HYPERLIQUID_ADDRESS', '0xabc')
  assert account_mode(hl) == 'address'
  clean_env.setenv('HYPERLIQUID_PRIVATE_KEY', '0xkey')
  assert account_mode(hl) == 'private'
  assert account_mode(Lighter(account_index=0, public=True)) == 'address'
  lighter = Lighter(address='$LIGHTER_ADDRESS', auth_token='$LIGHTER_AUTH_TOKEN')
  assert account_mode(lighter) == 'public'
  clean_env.setenv('LIGHTER_ADDRESS', '0xabc')
  assert account_mode(lighter) == 'address'
  clean_env.setenv('LIGHTER_AUTH_TOKEN', 'ro:token')
  assert account_mode(lighter) == 'token'
  # typed-lighter prefers an API key over the token (ADR 0040), so the mode does too.
  clean_env.setenv('LIGHTER_API_PRIVATE_KEY', 'key')
  assert account_mode(lighter) == 'private'
  aster = Aster()
  assert account_mode(aster) == 'public'
  clean_env.setenv('ASTER_USER', '0xuser')
  clean_env.setenv('ASTER_SIGNER_PRIVATE_KEY', '0xsigner')
  assert account_mode(aster) == 'private'


def fails(check: Callable[..., None], *args: object, **kwargs: object) -> str:
  """The fixed message a check raises, asserting it leaks no account value."""
  with pytest.raises(AccountCheckError) as error:
    check(*args, **kwargs)
  message = str(error.value)
  assert str(SECRET) not in message and 'SECRET' not in message
  return message


def trade(**update: object) -> Trade:
  """A valid fill, with fields replaced by `update`."""
  values: dict[str, object] = {
    'id': 'SECRET-FILL',
    'price': SECRET,
    'qty': Decimal('-1'),
    'time': END - timedelta(days=1),
    'maker': True,
    'fee': Trade.Fee(amount=Decimal('0.1'), asset='USDT'),
  }
  return Trade(**{**values, **update})  # type: ignore[arg-type]


def test_fees_check():
  """Rebates pass; non-finite, negative taker and whole-notional rates fail."""
  ok = Decimal('0.001')
  rebate = Fees(maker_buy=-ok, maker_sell=Decimal(0), taker_buy=ok, taker_sell=ok)
  reads.check_fees(rebate)
  fails(reads.check_fees, object())
  fails(reads.check_fees, Fees.symmetric(maker=ok, taker=Decimal('-0.001')))
  fails(reads.check_fees, Fees.symmetric(maker=Decimal(1), taker=ok))


def test_open_orders_check():
  """Empty passes; empty IDs, zero quantities and overfills fail."""
  reads.check_open_orders([])
  order = OrderState(
    id='SECRET-ID', price=SECRET, qty=Decimal(2), filled_qty=Decimal(1), active=True
  )
  reads.check_open_orders([order])
  for bad in (
    OrderState(id='', price=SECRET, qty=Decimal(2), filled_qty=Decimal(0), active=True),
    OrderState(
      id='x', price=-SECRET, qty=Decimal(2), filled_qty=Decimal(0), active=True
    ),
    OrderState(
      id='x', price=SECRET, qty=Decimal(0), filled_qty=Decimal(0), active=True
    ),
    OrderState(
      id='x', price=SECRET, qty=Decimal(2), filled_qty=Decimal(-1), active=True
    ),
    OrderState(
      id='x', price=SECRET, qty=Decimal(-2), filled_qty=Decimal(-3), active=True
    ),
  ):
    fails(reads.check_open_orders, [bad])
  fails(reads.check_open_orders, 'SECRET')
  fails(reads.check_open_orders, [SECRET])


def test_trades_check():
  """Window, prices, sides and the rules fee asset are enforced per fill."""
  reads.check_trades([], start=START, end=END, fee_asset='USDT')
  reads.check_trades([trade()], start=START, end=END, fee_asset='USDT')
  reads.check_trades([trade(fee=None)], start=START, end=END, fee_asset='USDT')
  reads.check_trades([trade()], start=START, end=END, fee_asset=None)
  for bad in (
    trade(time=END + timedelta(seconds=1)),
    trade(time=datetime(2026, 10, 1)),
    trade(price=Decimal(0)),
    trade(qty=Decimal(0)),
    trade(maker=1),
    trade(fee=Trade.Fee(amount=Decimal('NaN'), asset='USDT')),
    trade(fee=Trade.Fee(amount=SECRET, asset='')),
    trade(fee=Trade.Fee(amount=SECRET, asset='BNB')),
  ):
    fails(reads.check_trades, [bad], start=START, end=END, fee_asset='USDT')


def test_funding_payments_check():
  """Signed amounts pass inside the window; times outside it fail."""
  inside = FundingPayment(amount=-SECRET, time=END - timedelta(hours=1))
  reads.check_funding_payments([inside], start=START, end=END)
  outside = FundingPayment(amount=SECRET, time=START - timedelta(hours=1))
  fails(reads.check_funding_payments, [outside], start=START, end=END)
  fails(
    reads.check_funding_payments,
    [FundingPayment(amount=Decimal('Infinity'), time=END)],
    start=START,
    end=END,
  )


def test_position_checks():
  """Perpetual sizes are signed, agree and carry entry prices."""
  reads.check_position(Position(size=-SECRET))
  fails(reads.check_position, Position(size=Decimal('NaN')))
  perp = PerpPosition(size=-SECRET, entry_price=SECRET)
  reads.check_perp_position(perp, Position(size=-SECRET))
  reads.check_perp_position(PerpPosition(), Position())
  fails(reads.check_perp_position, perp, Position(size=SECRET))
  fails(reads.check_perp_position, PerpPosition(size=SECRET), Position(size=SECRET))
  fails(reads.check_perp_position, perp, None)


def test_liquidation_price_checks():
  """A liquidation price is positive and finite, or `None`; a flat position has none."""
  short = PerpPosition(size=-SECRET, entry_price=SECRET, liquidation_price=SECRET)
  reads.check_perp_position(short, Position(size=-SECRET))
  for bad in (Decimal(0), -SECRET, Decimal('Infinity')):
    invalid = PerpPosition(size=-SECRET, entry_price=SECRET, liquidation_price=bad)
    fails(reads.check_perp_position, invalid, Position(size=-SECRET))
  flat = PerpPosition(liquidation_price=SECRET)
  fails(reads.check_perp_position, flat, Position())


def test_collateral_checks():
  """Free never exceeds equity; margins are ordered and modes known."""
  reads.check_collateral(
    Collateral(equity=SECRET, free_collateral=Decimal(0)), spot=True
  )
  reads.check_collateral(
    Collateral(equity=-SECRET, free_collateral=-SECRET), spot=False
  )
  fails(
    reads.check_collateral,
    Collateral(equity=-SECRET, free_collateral=-SECRET),
    spot=True,
  )
  fails(
    reads.check_collateral,
    Collateral(equity=Decimal(0), free_collateral=SECRET),
    spot=False,
  )

  def perp(**update: object) -> PerpCollateral:
    """A valid cross bucket with fields replaced by `update`."""
    values: dict[str, object] = {
      'equity': SECRET,
      'free_collateral': SECRET / 2,
      'initial_margin': Decimal(2),
      'maintenance_margin': Decimal(1),
      'leverage': Decimal(0),
      'margin_mode': 'cross',
    }
    return PerpCollateral(**{**values, **update})  # type: ignore[arg-type]

  reads.check_perp_collateral(perp())
  for bad in (
    perp(initial_margin=Decimal(-1)),
    perp(maintenance_margin=Decimal(3)),
    perp(leverage=Decimal(-1)),
    perp(margin_mode='portfolio'),
    perp(free_collateral=SECRET * 2),
  ):
    fails(reads.check_perp_collateral, bad)
  fails(reads.check_perp_collateral, Collateral(equity=SECRET, free_collateral=SECRET))


def test_balance_checks():
  """Spot balances are non-negative, with the free part within the total."""
  ok = Balance(total=SECRET, free=Decimal(0))
  reads.check_balances(SpotBalances(base=ok, quote=ok))
  for bad in (
    Balance(total=SECRET, free=SECRET + 1),
    Balance(total=Decimal(0), free=-SECRET),
    Balance(total=Decimal('NaN'), free=Decimal(0)),
  ):
    fails(reads.check_balances, SpotBalances(base=ok, quote=bad))
  fails(reads.check_balances, ok)


def test_collateral_id_checks():
  """IDs lead with the account key and resolve to collateral; spot never negative."""
  good = Collateral(equity=SECRET, free_collateral=Decimal(0))
  debt = Collateral(equity=-SECRET, free_collateral=-SECRET)
  ids = {'acct:spot:0': good, 'acct:spot:1': good}
  reads.check_collateral_ids(
    ids, method='collateral_ids', account_id='acct', count=2, spot=True
  )
  reads.check_collateral_ids(
    {'acct:perp': debt}, method='collateral_id', account_id='acct', count=1, spot=False
  )
  for value, count, spot in (
    ({'other:spot:0': good, 'acct:spot:1': good}, 2, True),
    ({'acct:spot:0': debt, 'acct:spot:1': good}, 2, True),
    ({'acct:spot:0': good}, 2, True),
    ({'acct:perp': 'not collateral'}, 1, False),
    ('acct:perp', 1, False),
  ):
    fails(
      reads.check_collateral_ids,
      value,
      method='collateral_ids',
      account_id='acct',
      count=count,
      spot=spot,
    )


def test_leverage_and_available_notional_checks():
  """Leverage is positive; opening capacity is non-negative and may be capped."""
  reads.check_leverage(Decimal(5))
  for bad in (Decimal(0), Decimal('NaN'), 5):
    fails(reads.check_leverage, bad)
  reads.check_available_notional(Decimal(0))
  fails(reads.check_available_notional, -SECRET)


def test_remaining_position_limit_check():
  """Each direction is a non-negative notional or `None`; anything else fails."""
  reads.check_remaining_position_limit(RemainingPositionLimit())
  reads.check_remaining_position_limit(
    RemainingPositionLimit(long=Decimal(0), short=SECRET)
  )
  fails(reads.check_remaining_position_limit, RemainingPositionLimit(long=-SECRET))
  fails(
    reads.check_remaining_position_limit,
    RemainingPositionLimit(short=Decimal('NaN')),
  )
  fails(reads.check_remaining_position_limit, SECRET)


def test_trades_check_uses_the_collected_rules():
  """The dispatcher requires a rules read before judging fill fee assets."""
  result = AccountResults(account_id='acct', spot=True, start=START, end=END)
  result.values['trades_history'] = [trade()]
  fails(reads.check, 'trades_history', result)
  result.values['rules'] = Rules(
    fee_asset='USDT', tick_size=Decimal(1), step_size=Decimal(1), api=True
  )
  reads.check('trades_history', result)


def test_contract_kinds_keep_the_recorded_exclusions():
  """The contract's kinds scope exactly the reads recorded evidence excludes by kind."""
  from sdk_dev.repo import repo_root

  kinds = reads.market_kinds(repo_root())
  assert {m for m in reads.ACCOUNT_READS if kinds[m] == 'spot'} == {
    'balances',
    'collateral_ids',
  }
  assert {m for m in reads.ACCOUNT_READS if kinds[m] == 'perp'} == {
    'funding_payments',
    'position',
    'perp_position',
    'collateral',
    'perp_collateral',
    'leverage',
    'available_notional',
    'remaining_position_limit',
    'collateral_id',
  }
  from sdk_dev.integration.market.public import READS

  assert {m for m in READS if kinds.get(m) == 'perp'} == {
    'index',
    'next_funding',
    'funding_rates',
    'perp_stats',
  }


def test_exclusion_policy_order():
  """Static, perpetual-only, support, mode and Bitget Classic exclusions apply in order."""
  from sdk_dev.repo import repo_root
  from sdk_dev.support import load_impl_files

  impls = load_impl_files(repo_root() / 'packages/impl')
  kinds = reads.market_kinds(repo_root())

  def code(
    venue: str,
    exchange: str,
    method: str,
    mode: AccountMode = 'private',
    uta: bool | None = None,
  ) -> str | None:
    """The exclusion for one read."""
    return reads.account_exclusion(
      impls[venue],
      kinds=kinds,
      venue=venue,
      exchange_id=exchange,
      method=method,
      mode=mode,
      bitget_uta=uta,
    )

  assert code('lighter', 'perp', 'query_order') == 'order_lifecycle'
  assert code('lighter', 'spot', 'leverage') == 'perp_only'
  assert code('lighter', 'perp', 'balances') == 'spot_only'
  assert code('dydx', 'perp', 'balances') == 'spot_only'
  assert code('dydx', 'perp', 'collateral_id', 'address') is None
  assert code('bit2me', 'spot', 'fees') == 'unsupported'
  assert code('mexc', 'perp', 'open_orders') == 'unsupported'
  assert code('lighter', 'perp', 'open_orders', 'address') == 'credential_mode'
  assert code('lighter', 'perp', 'position', 'address') is None
  assert code('grvt', 'perp', 'position', 'address') == 'credential_mode'
  assert code('grvt', 'perp', 'fees', 'token') is None
  assert code('aster', 'perp', 'fees', 'public') == 'credential_mode'
  assert code('evedex', 'perp', 'fees', 'public') == 'public_only'
  assert code('evedex', 'perp', 'fees', 'token') is None
  assert code('evedex', 'perp', 'funding_payments', 'public') == 'unsupported'
  assert code('bitget', 'usdt', 'perp_collateral', uta=False) == 'bitget_classic'
  assert code('bitget', 'usdt', 'perp_collateral', uta=True) is None
  assert code('bitget', 'usdt', 'perp_collateral', uta=None) is None
