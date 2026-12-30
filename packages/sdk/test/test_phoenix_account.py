"""Which account and key a Phoenix account takes from the environment."""

import pytest

from tribulnation.sdk.impl import accounts
from tribulnation.sdk.impl.factories import phoenix


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch):
  """One account, its key and a node in the environment."""
  monkeypatch.setenv('PHOENIX_ADDRESS', 'A')
  monkeypatch.setenv('PHOENIX_PRIVATE_KEY', 'key of A')
  monkeypatch.setenv('PHOENIX_RPC_URL', 'node')
  monkeypatch.delenv('KEY_B', raising=False)
  monkeypatch.delenv('ADDRESS_B', raising=False)
  monkeypatch.setenv('BLANK', '')


@pytest.mark.parametrize(
  ('account', 'address', 'private_key'),
  [
    (accounts.Phoenix(), 'A', 'key of A'),
    (accounts.Phoenix(public=True, address='A'), 'A', None),
    (accounts.Phoenix(private_key='key of B'), None, 'key of B'),
    (accounts.Phoenix(address='B', private_key='key of B'), 'B', 'key of B'),
  ],
)
def test_environment_defaults(
  account: accounts.Phoenix, address: str | None, private_key: str | None
):
  """A public account never signs with the environment's key, and a configured key never
  gets the environment's address."""
  assert account.resolved_address == address
  assert account.resolved_private_key == private_key


@pytest.mark.parametrize(
  'account',
  [
    accounts.Phoenix(private_key='$KEY_B'),
    accounts.Phoenix(address='B', private_key='$KEY_B'),
    accounts.Phoenix(address='B', private_key=''),
    accounts.Phoenix(address='$ADDRESS_B'),
    accounts.Phoenix(address='$ADDRESS_B', private_key='key of B'),
    accounts.Phoenix(address='$BLANK', private_key='key of B'),
    accounts.Phoenix(public=True, address='A', private_key='key of B'),
  ],
)
def test_misconfigured_account_fails(account: accounts.Phoenix):
  """What a trading account names is never dropped for another's, and a public account
  never signs."""
  with pytest.raises(ValueError, match='_B is not set|is blank|takes no private_key'):
    account.verify_env_vars()


@pytest.mark.parametrize('blank', [True, False])
def test_an_empty_environment(monkeypatch: pytest.MonkeyPatch, blank: bool):
  """Without any address or key a public account still serves market data; another fails."""
  for name in ('PHOENIX_ADDRESS', 'PHOENIX_PRIVATE_KEY'):
    monkeypatch.setenv(name, '') if blank else monkeypatch.delenv(name)
  accounts.Phoenix(public=True, address='$ADDRESS_B').verify_env_vars()
  assert accounts.Phoenix(public=True).resolved_address is None
  with pytest.raises(ValueError, match='PHOENIX_ADDRESS'):
    accounts.Phoenix().verify_env_vars()


@pytest.mark.parametrize('address', ['', '$BLANK', '$ADDRESS_B'])
def test_a_public_address_that_is_not_set_is_no_address(address: str):
  """It is not replaced by the environment's, another account's."""
  assert accounts.Phoenix(public=True, address=address).resolved_address is None


def test_a_misconfigured_account_gets_no_report():
  """An account built in Python is checked too, never reported as the environment's."""
  with pytest.raises(ValueError, match='takes no private_key'):
    phoenix.report(accounts.Phoenix(public=True, private_key='key of B'), 'x')


def test_a_key_needs_a_node(monkeypatch: pytest.MonkeyPatch):
  """Orders are sent through a node, which has no default; reading needs none."""
  assert accounts.Phoenix().resolved_rpc_url == 'node'
  assert accounts.Phoenix(rpc_url='other').resolved_rpc_url == 'other'
  assert accounts.Phoenix(public=True).resolved_rpc_url is None
  monkeypatch.delenv('PHOENIX_RPC_URL')
  with pytest.raises(ValueError, match='PHOENIX_RPC_URL'):
    accounts.Phoenix().verify_env_vars()
  monkeypatch.delenv('PHOENIX_PRIVATE_KEY')
  accounts.Phoenix().verify_env_vars()


def test_secrets_are_not_printed():
  """Neither the key nor the node's URL, which often carries one."""
  assert 'secret' not in repr(accounts.Phoenix(private_key='secret', rpc_url='secret'))
