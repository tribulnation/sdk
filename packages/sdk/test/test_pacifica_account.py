"""Which account and key a Pacifica account takes from the environment."""

import pytest

from tribulnation.sdk.impl import accounts
from tribulnation.sdk.impl.factories import pacifica


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch):
  """One account and its key in the environment."""
  monkeypatch.setenv('PACIFICA_ADDRESS', 'A')
  monkeypatch.setenv('PACIFICA_PRIVATE_KEY', 'key of A')
  monkeypatch.delenv('KEY_B', raising=False)
  monkeypatch.delenv('ADDRESS_B', raising=False)
  monkeypatch.setenv('BLANK', '')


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
    accounts.Pacifica(address='B', private_key='$KEY_B'),
    accounts.Pacifica(address='B', private_key=''),
    accounts.Pacifica(address='$ADDRESS_B'),
    accounts.Pacifica(address='$ADDRESS_B', private_key='key of B'),
    accounts.Pacifica(address='$BLANK', private_key='key of B'),
    accounts.Pacifica(public=True, address='A', private_key='key of B'),
  ],
)
def test_misconfigured_account_fails(account: accounts.Pacifica):
  """What a trading account names is never dropped for another's, and a public account
  never signs."""
  with pytest.raises(ValueError, match='_B is not set|is blank|takes no private_key'):
    account.verify_env_vars()


@pytest.mark.parametrize('blank', [True, False])
def test_an_empty_environment(monkeypatch: pytest.MonkeyPatch, blank: bool):
  """Without any address or key a public account still serves market data; another fails."""
  for name in ('PACIFICA_ADDRESS', 'PACIFICA_PRIVATE_KEY'):
    monkeypatch.setenv(name, '') if blank else monkeypatch.delenv(name)
  accounts.Pacifica(public=True, address='$ADDRESS_B').verify_env_vars()
  assert accounts.Pacifica(public=True).resolved_address is None
  with pytest.raises(ValueError, match='PACIFICA_ADDRESS'):
    accounts.Pacifica().verify_env_vars()


@pytest.mark.parametrize('address', ['', '$BLANK', '$ADDRESS_B'])
def test_a_public_address_that_is_not_set_is_no_address(address: str):
  """It is not replaced by the environment's, another account's."""
  assert accounts.Pacifica(public=True, address=address).resolved_address is None


def test_a_misconfigured_account_gets_no_report():
  """An account built in Python is checked too, never reported as the environment's."""
  with pytest.raises(ValueError, match='takes no private_key'):
    pacifica.report(accounts.Pacifica(public=True, private_key='key of B'), 'x')
