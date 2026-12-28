"""Which key a Gate account takes from the environment."""

import pytest
from typing_extensions import Literal

from tribulnation.sdk.impl import accounts
from tribulnation.sdk.impl.factories import gate

CREDENTIALS = ('API_KEY', 'API_SECRET')


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch):
  """A live key in the environment, and none for the testnet."""
  for name in CREDENTIALS:
    monkeypatch.setenv(f'GATE_{name}', f'live {name}')
    monkeypatch.delenv(f'GATE_TESTNET_{name}', raising=False)
  monkeypatch.setenv('BLANK', '')


@pytest.mark.parametrize(
  ('account', 'credentials'),
  [
    (accounts.Gate(), ('live API_KEY', 'live API_SECRET')),
    (accounts.Gate(api_key='k', api_secret='s'), ('k', 's')),
    (accounts.Gate(public=True, api_key='k'), (None, None)),
    (accounts.Gate(venue='gate_testnet', public=True), (None, None)),
  ],
)
def test_credentials(
  account: accounts.Gate, credentials: tuple[str | None, str | None]
):
  """A private account has both, and a public one never takes any."""
  account.verify_env_vars()
  assert (account.resolved_api_key, account.resolved_api_secret) == credentials


def test_the_testnet_has_its_own_key(monkeypatch: pytest.MonkeyPatch):
  """The testnet reads its own variables."""
  for name in CREDENTIALS:
    monkeypatch.setenv(f'GATE_TESTNET_{name}', f'test {name}')
  account = accounts.Gate(venue='gate_testnet')
  assert (account.resolved_api_key, account.resolved_api_secret) == (
    'test API_KEY',
    'test API_SECRET',
  )


@pytest.mark.parametrize(
  'account',
  [
    accounts.Gate(api_key=''),
    accounts.Gate(api_secret='$BLANK'),
    accounts.Gate(venue='gate_testnet'),
  ],
)
def test_a_missing_credential_fails(account: accounts.Gate):
  """It is never replaced by another account's, nor by the live one on the testnet."""
  with pytest.raises(ValueError, match='is blank|is not set'):
    account.verify_env_vars()
  with pytest.raises(ValueError, match='is blank|is not set'):
    gate.market(account, 'x')


@pytest.mark.parametrize('venue', ['gate', 'gate_testnet'])
def test_a_public_market(venue: Literal['gate', 'gate_testnet']):
  """It opens the venue of the account, under the account's name."""
  market = gate.market(accounts.Gate(venue=venue, public=True), 'mine')
  assert (market.venue_id, market.account_id) == (venue, 'mine')
