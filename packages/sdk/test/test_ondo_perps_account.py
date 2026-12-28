"""Which key an Ondo Perps account takes from the environment."""

import pytest

from tribulnation.sdk.impl import accounts
from tribulnation.sdk.impl.factories import ondo_perps


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch):
  """A live key in the environment, and none for the sandbox."""
  monkeypatch.setenv('ONDO_PERPS_API_KEY', 'live key')
  monkeypatch.setenv('ONDO_PERPS_API_SECRET', 'live secret')
  monkeypatch.delenv('ONDO_PERPS_TESTNET_API_KEY', raising=False)
  monkeypatch.delenv('ONDO_PERPS_TESTNET_API_SECRET', raising=False)
  monkeypatch.delenv('UNSET', raising=False)
  monkeypatch.setenv('BLANK', '')


@pytest.mark.parametrize(
  ('account', 'credentials'),
  [
    (accounts.OndoPerps(), ('live key', 'live secret')),
    (accounts.OndoPerps(api_key='k', api_secret='s'), ('k', 's')),
    (accounts.OndoPerps(public=True), (None, None)),
    (accounts.OndoPerps(venue='ondo-perps-testnet', public=True), (None, None)),
  ],
)
def test_credentials(
  account: accounts.OndoPerps, credentials: tuple[str | None, str | None]
):
  """A private account has both, and a public one never takes the environment's."""
  account.verify_env_vars()
  assert (account.resolved_api_key, account.resolved_api_secret) == credentials


@pytest.mark.parametrize(
  'account',
  [
    accounts.OndoPerps(api_key=''),
    accounts.OndoPerps(api_secret=' '),
    accounts.OndoPerps(api_key='$BLANK'),
    accounts.OndoPerps(api_secret='$UNSET'),
    accounts.OndoPerps(venue='ondo-perps-testnet'),
    accounts.OndoPerps(venue='ondo-perps-testnet', api_key='k'),
  ],
)
def test_a_missing_credential_fails(account: accounts.OndoPerps):
  """It is never replaced by another account's, nor by the live one on the sandbox."""
  with pytest.raises(ValueError, match='is blank|is not set'):
    account.verify_env_vars()
  with pytest.raises(ValueError, match='is blank|is not set'):
    ondo_perps.market(account, 'x')


def test_the_sandbox_reads_its_own_key(monkeypatch: pytest.MonkeyPatch):
  """Though a live key is set too."""
  monkeypatch.setenv('ONDO_PERPS_TESTNET_API_KEY', 'sandbox key')
  monkeypatch.setenv('ONDO_PERPS_TESTNET_API_SECRET', 'sandbox secret')
  account = accounts.OndoPerps(venue='ondo-perps-testnet')
  credentials = (account.resolved_api_key, account.resolved_api_secret)
  assert credentials == ('sandbox key', 'sandbox secret')


def test_credentials_are_not_printed():
  """An account can end up in a log."""
  account = accounts.OndoPerps(api_key='literal key', api_secret='literal secret')
  assert 'literal' not in repr(account)
