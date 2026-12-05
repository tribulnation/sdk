"""Per-connection host overrides, from an accounts TOML table to the typed client.

typed-kucoin releases before host overrides take no `hosts`, so the client constructor is
replaced by a recorder that drops it before building the real client.
"""

from pathlib import Path

import pydantic
import pytest
from typing_extensions import Any
from typed_kucoin import KuCoin

from tribulnation.kucoin import Earn, KucoinMarket, Report, Wallet
from tribulnation.kucoin.core import Connection
from tribulnation.sdk import MarketSDK
from tribulnation.sdk.impl.accounts.base import load_accounts
from tribulnation.sdk.impl.factories import kucoin as factories

HOSTS: dict[Connection, str] = {
  'rest': 'spot.example.com',
  'futures_rest': 'futures.example.com',
  'futures_ws': 'futures-ws.example.com',
}

CONFIG = """
[accounts.kucoin]
venue = "kucoin"
order_transport = "ws"
hosts = { rest = "spot.example.com", futures_rest = "futures.example.com", futures_ws = "futures-ws.example.com" }

[accounts.plain]
venue = "kucoin"
"""


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
  """Record every `KuCoin.new` call's keywords, building the client without `hosts`."""
  monkeypatch.setenv('KUCOIN_API_KEY', 'key')
  monkeypatch.setenv('KUCOIN_API_SECRET', 'secret')
  monkeypatch.setenv('KUCOIN_API_PASSPHRASE', 'phrase')
  recorded: list[dict[str, Any]] = []
  original = KuCoin.new

  def new(**kwargs: Any) -> KuCoin:
    """Record the call and build the real client from the keywords it knows."""
    recorded.append(kwargs)
    return original(**{k: v for k, v in kwargs.items() if k != 'hosts'})

  monkeypatch.setattr(KuCoin, 'new', new)
  return recorded


async def test_account_table_hosts_reach_every_client(
  tmp_path: Path, calls: list[dict[str, Any]]
):
  """An inline `hosts` table validates into the account and reaches the Market, Earn,
  Wallet and Report clients; an account without one passes no `hosts`, leaving the
  client's own default (`KUCOIN_HOSTS`)."""
  path = tmp_path / 'engine.toml'
  path.write_text(CONFIG)
  accounts = load_accounts(path)
  account = accounts['kucoin']
  assert account.venue == 'kucoin' and account.hosts == HOSTS

  venue = await MarketSDK(accounts).venue('kucoin')
  assert isinstance(venue, KucoinMarket)
  assert calls[-1]['hosts'] == HOSTS and calls[-1]['public'] is False
  assert isinstance(factories.earn(account), Earn)
  assert isinstance(factories.wallet(account), Wallet)
  assert isinstance(factories.report(account, 'kucoin'), Report)
  assert [call['hosts'] for call in calls] == [HOSTS] * 4

  calls.clear()
  plain = await MarketSDK(accounts).venue('plain')
  assert isinstance(plain, KucoinMarket)
  assert calls == [
    {
      'api_key': 'key',
      'api_secret': 'secret',
      'api_passphrase': 'phrase',
      'public': False,
      'validate': True,
    }
  ]


def test_market_new_passes_hosts(calls: list[dict[str, Any]]):
  """`KucoinMarket.new(hosts=...)` and the public client both pass the overrides."""
  KucoinMarket.new(hosts=HOSTS)
  KucoinMarket.new(public=True, hosts={'rest': 'spot.example.com'})
  assert calls[0]['hosts'] == HOSTS
  assert calls[1]['hosts'] == {'rest': 'spot.example.com'} and calls[1]['public']


def test_unknown_connection_is_rejected(tmp_path: Path):
  """A misspelt connection fails when the accounts load, not on first use."""
  path = tmp_path / 'engine.toml'
  path.write_text(
    '[accounts.kucoin]\nvenue = "kucoin"\nhosts = { futures = "futures.example.com" }\n'
  )
  with pytest.raises(pydantic.ValidationError):
    load_accounts(path)
