"""Which account and key a Pacifica account takes from the environment."""

import pytest

from tribulnation.sdk.impl import accounts


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch):
  """One account and its key in the environment."""
  monkeypatch.setenv('PACIFICA_ADDRESS', 'A')
  monkeypatch.setenv('PACIFICA_PRIVATE_KEY', 'key of A')
  monkeypatch.delenv('KEY_B', raising=False)
  monkeypatch.delenv('ADDRESS_B', raising=False)


@pytest.mark.parametrize(
  ('account', 'address', 'private_key'),
  [
    (accounts.Pacifica(), 'A', 'key of A'),
    (accounts.Pacifica(public=True, address='A'), 'A', None),
    (accounts.Pacifica(private_key='key of B'), None, 'key of B'),
    (accounts.Pacifica(address='B', private_key='key of B'), 'B', 'key of B'),
  ],
)
def test_environment_defaults(
  account: accounts.Pacifica, address: str | None, private_key: str | None
):
  """A public account never signs with the environment's key, and a configured key never
  gets the environment's address."""
  assert account.resolved_address == address
  assert account.resolved_private_key == private_key


@pytest.mark.parametrize(
  'account',
  [
    accounts.Pacifica(private_key='$KEY_B'),
    accounts.Pacifica(address='$ADDRESS_B', private_key='key of B'),
  ],
)
def test_configured_account_must_be_set(account: accounts.Pacifica):
  """What names the account is never dropped for another."""
  with pytest.raises(ValueError, match='_B is not set'):
    account.verify_env_vars()
