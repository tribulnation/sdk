"""Several gateways from one config file: who serves what, and how clients reach it."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing_extensions import Sequence, cast
import asyncio

from aiohttp import web
import pytest
from typer.testing import CliRunner

from tribulnation.sdk import MarketSDK, NetworkError
from tribulnation.sdk.gateway import ProxySDK
from tribulnation.sdk.gateway.cli import app
from tribulnation.sdk.gateway.config import gateway_configs
from tribulnation.sdk.gateway.server import gateway_app
from tribulnation.sdk.impl.accounts import VenueId
from tribulnation.sdk.market import Exchange, TradingMarkets, TradingVenue
from tribulnation.sdk.market.venue import ExchangeDescription

ACCOUNTS = """
[accounts.hl]
venue = "hyperliquid"
public = true
[accounts.dydx1]
venue = "dydx"
public = true
[accounts.bitget1]
venue = "bitget"
public = true
"""


@pytest.fixture
def config(tmp_path: Path) -> Path:
  """Three accounts, `bitget1` in a gateway of its own."""
  path = tmp_path / 'sdk.toml'
  path.write_text(f"""
[gateway]
socket = "{tmp_path}/default.sock"
[gateway.busy]
socket = "{tmp_path}/busy.sock"
accounts = ["bitget1"]
{ACCOUNTS}""")
  return path


@dataclass
class Venue(TradingVenue):
  """A venue that only says who it is."""

  account: str

  @property
  def venue_id(self) -> VenueId:
    """Any venue will do."""
    return 'hyperliquid'

  @property
  def account_id(self) -> str:
    """The account it was opened for."""
    return self.account

  async def exchanges(self) -> Sequence[ExchangeDescription]:
    """Name the account in the only exchange."""
    return [{'id': self.account, 'type': 'spot', 'name': self.account}]

  async def exchange(self, exchange_id: str, /) -> Exchange:
    """No exchange is opened here."""
    raise NotImplementedError


@dataclass
class Accounts(TradingMarkets):
  """The SDK behind one gateway."""

  accounts: list[str]

  async def venues(self) -> Sequence[str]:
    """List the accounts."""
    return self.accounts

  async def venue(self, id: str, /) -> TradingVenue:
    """Open an account's venue."""
    if id not in self.accounts:
      raise ValueError(f'{id} is not served here')
    return Venue(id)


@asynccontextmanager
async def serving(config: Path, name: str | None) -> AsyncIterator[None]:
  """Run one of the configured gateways."""
  gateway = gateway_configs(config)[name]
  runner = web.AppRunner(gateway_app(Accounts(gateway.accounts)), shutdown_timeout=1)
  await runner.setup()
  await web.UnixSite(runner, gateway.socket).start()
  try:
    yield
  finally:
    await runner.cleanup()


async def test_each_account_goes_through_its_own_gateway(config: Path):
  """Both kinds of account answer, and `venues` joins the gateways."""
  async with serving(config, None), serving(config, 'busy'):
    async with ProxySDK.load(config) as sdk:
      for account in ('hl', 'dydx1', 'bitget1'):
        [exchange] = await (await sdk.venue(account)).exchanges()
        assert exchange['id'] == account
      assert sorted(await sdk.venues()) == ['bitget1', 'dydx1', 'hl']
      with pytest.raises(ValueError, match='No account found'):
        await sdk.market('typo:spot:BTC')


async def test_a_gateway_that_is_down_fails_only_its_accounts(config: Path):
  """No other gateway is asked instead, and it is reached once it is up."""
  async with serving(config, None), ProxySDK.load(config) as sdk:
    hl = await sdk.venue('hl')
    with pytest.raises(NetworkError, match='nothing was sent'):
      await sdk.venue('bitget1')
    with pytest.raises(NetworkError, match='nothing was sent'):
      await sdk.venues()
    assert len(await hl.exchanges()) == 1
    async with serving(config, 'busy'):
      assert (await sdk.venue('bitget1')).account_id == 'bitget1'


async def test_a_failed_first_call_leaves_no_connection_open(config: Path):
  """`venues` stops connecting to the gateways that are up when another is down."""
  async with serving(config, None):
    before = asyncio.all_tasks()
    async with ProxySDK.load(config) as sdk:
      with pytest.raises(NetworkError, match='nothing was sent'):
        await sdk.venues()
    await asyncio.sleep(0.1)
    assert asyncio.all_tasks() == before


async def test_the_default_gateway_is_not_needed_without_accounts(
  config: Path, tmp_path: Path
):
  """With every account listed, only the named gateways are asked."""
  text = config.read_text()
  config.write_text(text.replace('["bitget1"]', '["bitget1", "hl", "dydx1"]'))
  async with serving(config, 'busy'), ProxySDK.load(config) as sdk:
    assert await sdk.venues() == ['bitget1', 'hl', 'dydx1']


@pytest.mark.parametrize(
  ('args', 'socket', 'accounts'),
  [
    ([], 'default.sock', ['hl', 'dydx1']),
    (['busy'], 'busy.sock', ['bitget1']),
    (['busy', '-s', 'other.sock'], 'other.sock', ['bitget1']),
  ],
)
def test_the_command_starts_one_gateway(
  config: Path,
  monkeypatch: pytest.MonkeyPatch,
  args: list[str],
  socket: str,
  accounts: list[str],
):
  """The default one without the listed accounts, a named one with only its own."""
  from tribulnation.sdk.gateway import server

  started: list[tuple[str, list[str]]] = []

  async def run_gateway(
    socket_path: str, sdk: TradingMarkets, *, browser: object = None
  ):
    """Capture startup without connecting to a venue."""
    started.append((Path(socket_path).name, list(cast(MarketSDK, sdk).accounts)))

  monkeypatch.setattr(server, 'run_gateway', run_gateway)
  result = CliRunner().invoke(app, [*args, '-c', str(config)])
  assert result.exit_code == 0, result.output
  assert started == [(socket, accounts)]


def test_the_command_refuses_an_unknown_gateway(config: Path):
  """A typo does not start the default gateway."""
  result = CliRunner().invoke(app, ['bussy', '-c', str(config)])
  assert result.exit_code == 2 and 'gateway.bussy' in result.output


@pytest.mark.parametrize(
  ('gateways', 'error'),
  [
    ('[gateway.a]\nsocket="/a"\naccounts=["typo"]', "unknown account: 'typo'"),
    (
      '[gateway.a]\nsocket="/a"\naccounts=["hl"]\n'
      '[gateway.b]\nsocket="/b"\naccounts=["hl"]',
      "'hl' is listed twice",
    ),
    (
      '[gateway.a]\nsocket="/a"\naccounts=["hl"]\n'
      '[gateway.b]\nsocket="/x/../a"\naccounts=["dydx1"]',
      'same socket',
    ),
    (
      '[gateway.a]\nsocket="/tmp/tribulnation-sdk.sock"\naccounts=["hl"]',
      'same socket',
    ),
    ('[gateway.a]\naccounts=["hl"]', 'a.socket'),
    ('[gateway.a]\nsocket="/a"', 'a.accounts'),
    ('[gateway.a]\nsocket="/a"\naccounts=["hl"]\nruntime="rust"', 'a.runtime'),
  ],
)
def test_wrong_gateways_are_refused_at_load(tmp_path: Path, gateways: str, error: str):
  """By the client and the command alike, before anything starts."""
  path = tmp_path / 'sdk.toml'
  path.write_text(gateways + ACCOUNTS)
  with pytest.raises(ValueError, match=error):
    ProxySDK.load(path)
  result = CliRunner().invoke(app, ['-c', str(path)])
  assert isinstance(result.exception, ValueError)
