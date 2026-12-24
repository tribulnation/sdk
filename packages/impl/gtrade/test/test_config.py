"""The account configuration, through the SDK's own entry points."""

import pytest
from tribulnation.gtrade.core import PUBLIC_NODE
from tribulnation.gtrade import GTradeMarket
from tribulnation.sdk import MarketSDK, ReportSDK
from tribulnation.sdk.impl.accounts import GTrade

from .rows import AGENT, AGENT_KEY, TRADER, account


NODE = 'https://node.example/secret-path'


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch):
  """Leave the machine's own credentials out."""
  for name in ('ADDRESS', 'AGENT_PRIVATE_KEY', 'API_KEY', 'RPC_URL'):
    monkeypatch.delenv(f'GTRADE_{name}', raising=False)


@pytest.mark.parametrize(
  'account, missing',
  [
    (GTrade(agent_private_key=AGENT_KEY, rpc_url=NODE), 'GTRADE_ADDRESS'),
    (GTrade(address=TRADER), 'GTRADE_AGENT_PRIVATE_KEY'),
    (GTrade(address=TRADER, api_key='$GTRADE_API_KEY'), 'GTRADE_API_KEY'),
    (GTrade(address=TRADER, agent_private_key=AGENT_KEY), 'GTRADE_RPC_URL'),
  ],
)
def test_a_private_account_needs_its_address_a_key_and_a_node(
  account: GTrade, missing: str
):
  """There is no default node: an agent key without one fails before trading."""
  with pytest.raises(ValueError, match=missing):
    account.verify_env_vars()


def test_an_api_key_needs_no_node():
  """It only reads."""
  GTrade(address=TRADER, api_key='gk_test').verify_env_vars()


def test_the_node_url_and_the_keys_stay_out_of_the_repr():
  """The node's URL often carries a key."""
  account = GTrade(
    address=TRADER, agent_private_key=AGENT_KEY, api_key='gk_test', rpc_url=NODE
  )
  venue = MarketSDK({'main': account}).all['main']
  for text in (repr(account), repr(venue)):
    assert 'secret-path' not in text and 'gk_test' not in text
    assert AGENT_KEY.removeprefix('0x') not in text


@pytest.mark.parametrize(
  ('account', 'node'),
  [
    (GTrade(public=True, address=TRADER), PUBLIC_NODE),
    (GTrade(public=True, address=TRADER, rpc_url=NODE), NODE),
    (GTrade(public=True, address=TRADER, agent_private_key=AGENT_KEY), NODE),
    (GTrade(address=TRADER, agent_private_key=AGENT_KEY), NODE),
  ],
)
def test_a_public_account_leaves_the_environments_node_alone(
  monkeypatch: pytest.MonkeyPatch, account: GTrade, node: str | None
):
  """It has nothing to send, unless it names an agent key; its own URL still counts."""
  monkeypatch.setenv('GTRADE_RPC_URL', NODE)
  venue = MarketSDK({'main': account}).all['main']
  assert isinstance(venue, GTradeMarket)
  assert (account.resolved_rpc_url or PUBLIC_NODE, venue.shared.client.node.url) == (
    node,
    node,
  )


def test_the_account_reaches_the_client():
  """The configured agent signs, for the configured trader, under the configured cap."""
  account = GTrade(
    address=TRADER, agent_private_key=AGENT_KEY, rpc_url=NODE, max_fee_per_gas=5
  )
  venue = MarketSDK({'main': account}).all['main']
  assert isinstance(venue, GTradeMarket)
  shared = venue.shared
  assert shared.client.credentials is not None
  assert shared.client.credentials.agent is not None
  assert shared.client.credentials.agent.address == AGENT
  assert shared.client.node.url == NODE
  assert (shared.address, shared.sender.max_fee_per_gas) == (TRADER, 5)


def test_a_report_needs_only_the_address():
  """Its reads are public."""
  account = GTrade(public=True, address=TRADER)
  assert ReportSDK({'main': account}).venue('main') is not None
  with pytest.raises(ValueError, match='address'):
    ReportSDK({'main': GTrade(public=True)}).venue('main')


@pytest.mark.parametrize(
  ('account', 'reads', 'trades'),
  [
    (GTrade(), True, True),
    (GTrade(api_key='$GTRADE_API_KEY'), True, False),
    (GTrade(public=True), False, False),
    (GTrade(public=True, agent_private_key=AGENT_KEY), True, True),
  ],
)
def test_the_environments_keys_go_where_they_are_wanted(
  monkeypatch: pytest.MonkeyPatch, account: GTrade, reads: bool, trades: bool
):
  """An account that is public, or names an API key, does not trade because another
  account's agent key is in the environment."""
  monkeypatch.setenv('GTRADE_ADDRESS', TRADER)
  monkeypatch.setenv('GTRADE_AGENT_PRIVATE_KEY', AGENT_KEY)
  monkeypatch.setenv('GTRADE_API_KEY', 'gk_test')
  monkeypatch.setenv('GTRADE_RPC_URL', NODE)
  venue = MarketSDK({'main': account}).all['main']
  assert isinstance(venue, GTradeMarket)
  credentials = venue.shared.client.credentials
  assert (credentials is not None) == reads
  assert (credentials is not None and credentials.agent is not None) == trades
