"""Which wallet, key and node a GMX account takes from the environment."""

import pytest

from tribulnation.sdk.impl import accounts


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch):
  """One wallet, its key and a node on Arbitrum, and nothing for the testnet."""
  monkeypatch.setenv('GMX_ADDRESS', 'A')
  monkeypatch.setenv('GMX_PRIVATE_KEY', 'key of A')
  monkeypatch.setenv('GMX_RPC_URL', 'node')
  for name in ('ADDRESS', 'PRIVATE_KEY', 'RPC_URL'):
    monkeypatch.delenv(f'GMX_TESTNET_{name}', raising=False)


@pytest.mark.parametrize(
  ('account', 'address', 'private_key', 'rpc_url'),
  [
    (accounts.GMX(), None, 'key of A', 'node'),
    (accounts.GMX(address='B'), 'B', None, 'node'),
    (accounts.GMX(private_key='key of B'), None, 'key of B', 'node'),
    (accounts.GMX(public=True), 'A', None, None),
    (accounts.GMX(public=True, private_key='key of B'), None, 'key of B', 'node'),
    (accounts.GMX(venue='gmx_testnet', public=True), None, None, None),
    (accounts.GMX(venue='gmx_testnet', address='B'), 'B', None, None),
  ],
)
def test_environment_defaults(
  account: accounts.GMX,
  address: str | None,
  private_key: str | None,
  rpc_url: str | None,
):
  """An account meant to read never gets the environment's key, a key never gets another
  wallet's address, and the networks never mix."""
  account.verify_env_vars()
  assert account.resolved_address == address
  assert account.resolved_private_key == private_key
  assert account.resolved_rpc_url == rpc_url


@pytest.mark.parametrize(
  'account',
  [
    accounts.GMX(venue='gmx_testnet'),
    accounts.GMX(private_key='$GMX_TESTNET_PRIVATE_KEY'),
    accounts.GMX(address='$GMX_TESTNET_ADDRESS'),
    accounts.GMX(rpc_url='$GMX_TESTNET_RPC_URL'),
  ],
)
def test_a_missing_variable_fails(account: accounts.GMX):
  """What an account names, or needs, is never dropped silently."""
  with pytest.raises(ValueError, match='GMX_TESTNET_.* is not set'):
    account.verify_env_vars()


def test_the_key_and_the_node_are_not_printed():
  """Both are secrets."""
  account = accounts.GMX(private_key='secret key', rpc_url='secret node')
  assert 'secret' not in repr(account)
