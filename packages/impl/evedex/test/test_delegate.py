"""Delegate credentials are explicit and cannot become an owner login."""

from types import SimpleNamespace

import pytest
from tribulnation.evedex import EvedexMarket, Report
from tribulnation.evedex.market.history import trades_stream
from tribulnation.sdk.core import AuthError
from tribulnation.sdk.impl.accounts.evedex import Evedex as AccountConfig
from tribulnation.sdk.impl.factories.evedex import market, report

KEY = '0x' + bytes(range(1, 33)).hex()
"""Deterministic public test bytes, never a service credential."""
OWNER = '0x0000000000000000000000000000000000000001'


def config(**kwargs):
  """One explicitly configured delegate account."""
  return AccountConfig(
    delegate_private_key=KEY, owner_address=OWNER, api_key='TEST_API_KEY', **kwargs
  )


def test_delegate_ignores_owner_environment(monkeypatch):
  """Factory forwarding preserves delegation and no owner session exists."""
  monkeypatch.setenv('EVEDEX_PRIVATE_KEY', 'owner-key-must-not-be-resolved')
  account = config()
  account.verify_env_vars()
  assert account.resolved_private_key is None
  venue = market(account, 'example')
  client = venue.shared.client
  assert client.credentials.delegated
  assert client.credentials.owner_address == OWNER
  assert client.auth_client.session is None
  assert client.exchange_client.session is None
  assert KEY not in repr(account)
  assert 'TEST_API_KEY' not in repr(account)
  snapshot = report(account, 'example')
  assert snapshot.shared.client.credentials.delegated


def test_explicit_environment_references(monkeypatch):
  """Only named delegate fields resolve; defaults never choose a signing key."""
  monkeypatch.setenv('OCT_TEST_KEY', KEY)
  monkeypatch.setenv('OCT_TEST_API', 'TEST_API_KEY')
  monkeypatch.setenv('OCT_TEST_OWNER', OWNER)
  account = AccountConfig(
    delegate_private_key='$OCT_TEST_KEY',
    owner_address='$OCT_TEST_OWNER',
    api_key='$OCT_TEST_API',
  )
  account.verify_env_vars()
  assert account.resolved_delegate_private_key == KEY
  assert account.resolved_owner_address == OWNER
  assert account.resolved_api_key == 'TEST_API_KEY'


@pytest.mark.parametrize(
  'kwargs',
  [
    {'delegate_private_key': KEY},
    {'owner_address': OWNER, 'api_key': 'TEST_API_KEY'},
    {'delegate_private_key': KEY, 'owner_address': OWNER},
    {
      'delegate_private_key': KEY,
      'owner_address': OWNER,
      'api_key': 'TEST_API_KEY',
      'private_key': KEY,
    },
    {
      'delegate_private_key': KEY,
      'owner_address': OWNER,
      'api_key': 'TEST_API_KEY',
      'public': True,
    },
  ],
)
def test_invalid_config_never_falls_back(kwargs, monkeypatch):
  """The owner's configured environment cannot repair incomplete delegation."""
  monkeypatch.setenv('EVEDEX_PRIVATE_KEY', KEY)
  monkeypatch.setenv('EVEDEX_API_KEY', 'IMPLICIT_API_KEY')
  with pytest.raises(ValueError):
    AccountConfig(**kwargs).verify_env_vars()


def test_owner_setup_unchanged(monkeypatch):
  """Existing owner-key configuration retains its environment default and session."""
  monkeypatch.setenv('EVEDEX_PRIVATE_KEY', KEY)
  account = AccountConfig()
  account.verify_env_vars()
  venue = market(account, 'example')
  assert not venue.shared.client.credentials.delegated
  assert venue.shared.client.exchange_client.session is not None


@pytest.mark.asyncio
async def test_delegate_stream_fails_before_network():
  """No stream is silently replaced with non-durable polling."""
  shared = SimpleNamespace(
    client=SimpleNamespace(credentials=SimpleNamespace(delegated=True))
  )
  with pytest.raises(AuthError, match='no private fills stream'):
    async with trades_stream(shared, 'BTCUSD'):
      pytest.fail('A delegate stream must be refused')


def test_direct_constructors():
  """Both public surfaces forward delegate configuration to the Typed client."""
  for surface in (EvedexMarket, Report):
    result = surface.new(
      delegate_private_key=KEY, owner_address=OWNER, api_key='TEST_API_KEY'
    )
    assert result.shared.client.credentials.delegated


@pytest.mark.asyncio
async def test_owner_stream_guard_accepts_older_credentials():
  """Owner streams do not require the new delegate flag on older Typed clients."""

  class OwnerPathReached(Exception):
    """Stop once the legacy owner-stream path is reached, before any network call."""

  async def instrument(name):
    raise OwnerPathReached

  shared = SimpleNamespace(
    client=SimpleNamespace(credentials=SimpleNamespace(account=object())),
    require_wallet=lambda: None,
    instrument=instrument,
  )
  with pytest.raises(OwnerPathReached):
    async with trades_stream(shared, 'BTCUSD'):
      pytest.fail('A network stream must not open in this test')


def test_browser_report_never_opens_the_session(tmp_path):
  """A report reads with the API key; only the market owns the session file's lease."""
  account = config(login='browser', session_file=str(tmp_path / 'session.json'))
  assert market(account, 'example').shared.browser_session is not None
  snapshot = report(account, 'example')
  assert snapshot.shared.browser_session is None
  assert snapshot.shared.client.credentials.delegated
  assert len(list(snapshot.shared.resources())) == 1
