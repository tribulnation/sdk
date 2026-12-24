"""Which key an OKX account takes from the environment, and on which sites it has a demo."""

import pytest

from tribulnation.sdk import AuthError
from tribulnation.sdk.impl import accounts
from tribulnation.sdk.impl.factories import okx

CREDENTIALS = ('API_KEY', 'API_SECRET', 'PASSPHRASE')


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch):
  """A live key in the environment, and none for demo trading."""
  for name in CREDENTIALS:
    monkeypatch.setenv(f'OKX_{name}', f'live {name}')
    monkeypatch.delenv(f'OKX_TESTNET_{name}', raising=False)
  monkeypatch.delenv('UNSET', raising=False)
  monkeypatch.setenv('BLANK', '')


def resolved(account: accounts.Okx) -> tuple[str | None, str | None, str | None]:
  """The account's three credentials."""
  return (
    account.resolved_api_key,
    account.resolved_api_secret,
    account.resolved_passphrase,
  )


@pytest.mark.parametrize(
  ('account', 'credentials'),
  [
    (accounts.Okx(), ('live API_KEY', 'live API_SECRET', 'live PASSPHRASE')),
    (accounts.Okx(api_key='k', api_secret='s', passphrase='p'), ('k', 's', 'p')),
    (accounts.Okx(public=True), (None, None, None)),
    (accounts.Okx(public=True, api_key='k'), (None, None, None)),
    (accounts.Okx(venue='okx_testnet', public=True), (None, None, None)),
  ],
)
def test_credentials(
  account: accounts.Okx, credentials: tuple[str | None, str | None, str | None]
):
  """A private account has all three, and a public one never takes any."""
  account.verify_env_vars()
  assert resolved(account) == credentials


def test_demo_has_its_own_key(monkeypatch: pytest.MonkeyPatch):
  """Demo trading reads the demo variables."""
  for name in CREDENTIALS:
    monkeypatch.setenv(f'OKX_TESTNET_{name}', f'demo {name}')
  assert resolved(accounts.Okx(venue='okx_testnet')) == (
    'demo API_KEY',
    'demo API_SECRET',
    'demo PASSPHRASE',
  )


@pytest.mark.parametrize(
  'account',
  [
    accounts.Okx(api_key=''),
    accounts.Okx(api_secret=' '),
    accounts.Okx(passphrase='$BLANK'),
    accounts.Okx(passphrase='$UNSET'),
    accounts.Okx(venue='okx_testnet'),
    accounts.Okx(venue='okx_testnet', api_key='k', api_secret='s'),
  ],
)
def test_a_missing_credential_fails(account: accounts.Okx):
  """It is never replaced by another account's, nor by the live one on demo."""
  with pytest.raises(ValueError, match='is blank|is not set'):
    account.verify_env_vars()
  for factory in (okx.market, okx.report):
    with pytest.raises(ValueError, match='is blank|is not set'):
      factory(account, 'x')


async def test_a_public_market_has_no_key():
  """Nor one from the environment: what needs a key is refused before it is sent."""
  spot = await okx.market(accounts.Okx(public=True), 'x').spot_exchange('spot')
  with pytest.raises(AuthError):
    await spot.balance('USDC')


def test_a_public_account_has_no_report():
  """Every read of a report needs a key."""
  with pytest.raises(ValueError, match='needs an API key'):
    okx.report(accounts.Okx(public=True), 'x')


def test_no_demo_on_tr():
  """The `tr` site has no documented demo trading."""
  accounts.Okx(site='tr')
  with pytest.raises(ValueError, match='tr'):
    accounts.Okx(venue='okx_testnet', site='tr')
