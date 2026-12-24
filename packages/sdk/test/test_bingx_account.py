"""Which key a BingX account takes from the environment."""

import pytest

from tribulnation.sdk.impl import accounts
from tribulnation.sdk.impl.factories import bingx


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch):
  """A live key in the environment, and none for demo trading."""
  monkeypatch.setenv('BINGX_API_KEY', 'live key')
  monkeypatch.setenv('BINGX_API_SECRET', 'live secret')
  monkeypatch.delenv('BINGX_TESTNET_API_KEY', raising=False)
  monkeypatch.delenv('BINGX_TESTNET_API_SECRET', raising=False)
  monkeypatch.delenv('UNSET', raising=False)
  monkeypatch.setenv('BLANK', '')


@pytest.mark.parametrize(
  ('account', 'credentials'),
  [
    (accounts.Bingx(), ('live key', 'live secret')),
    (accounts.Bingx(api_key='k', api_secret='s'), ('k', 's')),
    (accounts.Bingx(public=True), (None, None)),
    (accounts.Bingx(venue='bingx_testnet', public=True), (None, None)),
  ],
)
def test_credentials(
  account: accounts.Bingx, credentials: tuple[str | None, str | None]
):
  """A private account has both, and a public one never takes the environment's."""
  account.verify_env_vars()
  assert (account.resolved_api_key, account.resolved_api_secret) == credentials


@pytest.mark.parametrize(
  'account',
  [
    accounts.Bingx(api_key=''),
    accounts.Bingx(api_secret=' '),
    accounts.Bingx(api_key='$BLANK'),
    accounts.Bingx(api_secret='$UNSET'),
    accounts.Bingx(venue='bingx_testnet'),
    accounts.Bingx(venue='bingx_testnet', api_key='k'),
  ],
)
def test_a_missing_credential_fails(account: accounts.Bingx):
  """It is never replaced by another account's, nor by the live one on demo."""
  with pytest.raises(ValueError, match='is blank|is not set'):
    account.verify_env_vars()
  with pytest.raises(ValueError, match='is blank|is not set'):
    bingx.market(account, 'x')
