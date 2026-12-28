"""Which secret a Backpack account takes from the environment."""

import pytest

from tribulnation.sdk.impl import accounts
from tribulnation.sdk.impl.factories import backpack


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch):
  """A secret in the environment."""
  monkeypatch.setenv('BACKPACK_API_SECRET', 'secret')
  monkeypatch.delenv('UNSET', raising=False)
  monkeypatch.setenv('BLANK', '')


@pytest.mark.parametrize(
  ('account', 'secret'),
  [
    (accounts.Backpack(), 'secret'),
    (accounts.Backpack(api_secret='mine'), 'mine'),
    (accounts.Backpack(public=True), None),
  ],
)
def test_secret(account: accounts.Backpack, secret: str | None):
  """A public account never takes the environment's."""
  account.verify_env_vars()
  assert account.resolved_api_secret == secret


@pytest.mark.parametrize('secret', ['', ' ', '$BLANK', '$UNSET'])
def test_a_missing_secret_fails(secret: str):
  """It never turns into a public account."""
  account = accounts.Backpack(api_secret=secret)
  with pytest.raises(ValueError, match='is blank|is not set'):
    account.verify_env_vars()
  with pytest.raises(ValueError, match='is blank|is not set'):
    backpack.market(account, 'x')


def test_a_public_account_has_no_report():
  """Snapshots need the account."""
  with pytest.raises(ValueError, match='needs its api_secret'):
    backpack.report(accounts.Backpack(public=True), 'x')
