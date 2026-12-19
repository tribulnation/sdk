"""Browser capabilities, origin boundaries, no-token responses and listener lifetime."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncio
import os
import time

from aiohttp.test_utils import TestClient, TestServer
import pytest
from tribulnation.sdk.gateway.browser import (
  ANNOUNCE_EVERY,
  Login,
  login_app,
  browser_lifetime,
)
from tribulnation.sdk.gateway.config import BrowserConfig, browser_config
from tribulnation.sdk import MarketSDK


@pytest.mark.asyncio
async def test_one_time_origin_checked_flow_without_token_responses():
  """Only a live same-origin capability can submit a wallet signature."""
  cfg = BrowserConfig()
  session = SimpleNamespace(
    tokens=None,
    expected_wallet='0x' + '1' * 40,
    profile=SimpleNamespace(chain_id=42161),
    challenge=AsyncMock(return_value='fixture SIWE message'),
    complete=AsyncMock(),
  )
  login = Login('example', MarketSDK(), cfg, session=session)
  path = '/connect/' + login.code
  async with TestClient(TestServer(login_app([login], cfg))) as client:
    headers = {'Host': '127.0.0.1:3122', 'Origin': cfg.origin}
    response = await client.get(path, headers=headers)
    body = await response.text()
    assert response.status == 200 and 'Connect EVEDEX' in body
    assert response.headers['Cache-Control'] == 'no-store'
    assert "default-src 'none'" in response.headers['Content-Security-Policy']
    assert 'accessToken' not in body and 'refreshToken' not in body
    response = await client.post(
      path + '/challenge',
      headers={'Host': '127.0.0.1:3122', 'Origin': 'https://foreign.example'},
      json={'wallet': '0x' + '1' * 40},
    )
    assert response.status == 403
    response = await client.post(
      path + '/challenge', headers=headers, json={'wallet': '0x' + '1' * 40}
    )
    assert response.status == 200
    assert (await response.json())['message'] == 'fixture SIWE message'
    response = await client.post(
      path + '/complete',
      headers=headers,
      json={'wallet': '0x' + '1' * 40, 'signature': 'fixture'},
    )
    assert await response.json() == {'connected': True}
    session.complete.assert_awaited_once()
    response = await client.post(path + '/complete', headers=headers, json={})
    assert response.status == 404
    assert (await client.get(path, headers={'Host': 'foreign.example'})).status == 403


@pytest.mark.asyncio
async def test_expiry_retry_and_safe_error_messages():
  """Expired links are replaced, and backend exception bodies never escape."""
  cfg = BrowserConfig()
  session = SimpleNamespace(
    tokens=None,
    expected_wallet='0x' + '1' * 40,
    profile=SimpleNamespace(chain_id=42161),
    challenge=AsyncMock(side_effect=RuntimeError('PRIVATE_TOKEN_FIXTURE')),
  )
  login = Login('example', MarketSDK(), cfg, session=session)
  old_code = login.code
  login.issued = time.monotonic() - 1000
  async with TestClient(TestServer(login_app([login], cfg))) as client:
    headers = {'Host': '127.0.0.1:3122', 'Origin': cfg.origin}
    assert (await client.get('/connect/' + old_code, headers=headers)).status == 404
    login.announce()
    assert login.code != old_code
    response = await client.post(
      '/connect/' + login.code + '/challenge',
      headers=headers,
      json={'wallet': '0x' + '1' * 40},
    )
    assert response.status == 400
    assert 'PRIVATE_TOKEN_FIXTURE' not in await response.text()


def test_browser_network_config_and_shared_toml(tmp_path):
  """Unsafe public binds fail; gateway and Engine read the same config block."""
  with pytest.raises(ValueError, match='HTTPS'):
    BrowserConfig(host='0.0.0.0')
  with pytest.raises(ValueError, match='HTTPS'):
    BrowserConfig(public_url='http://example.test')
  assert (
    BrowserConfig(host='0.0.0.0', public_url='https://login.example.test').origin
    == 'https://login.example.test'
  )
  path = tmp_path / 'engine.toml'
  path.write_text('[auth.browser]\nport=4132\n')
  assert browser_config(path).port == 4132


@pytest.mark.asyncio
async def test_no_browser_accounts_never_bind_a_port(monkeypatch):
  """Existing owner-mode gateways start with no new listener."""
  from aiohttp import web

  def forbidden(*args, **kwargs):
    """Fail if an owner-only configuration starts a listener."""
    raise AssertionError('Unexpected browser listener')

  monkeypatch.setattr(web, 'TCPSite', forbidden)
  async with browser_lifetime(MarketSDK(), BrowserConfig()):
    pass


def test_announce_prints_a_link_at_most_every_few_minutes(capsys):
  """Repeated login requests reuse a live link quietly; a used one is replaced."""
  login = Login('example', MarketSDK(), BrowserConfig())
  login.announce()
  first = login.code
  for _ in range(5):
    login.announce()
  assert capsys.readouterr().out.count('/connect/' + first) == 1
  login.announced -= ANNOUNCE_EVERY
  login.announce()
  assert capsys.readouterr().out.count('/connect/' + first) == 1
  login.used = True
  login.announce()
  assert login.code != first and login.code in capsys.readouterr().out


@pytest.mark.asyncio
async def test_revocation_after_restart_prints_a_fresh_link(
  tmp_path, monkeypatch, capsys
):
  """With nobody opening the startup link, a later revoked refresh still announces."""
  from datetime import datetime, timezone

  from aiohttp import web
  from eth_account import Account
  import httpx
  from tribulnation.evedex import EvedexMarket, core
  from typed_core.http import HttpClient
  from typed_evedex.core.exc import AuthError
  from tribulnation.sdk.impl.accounts import Evedex

  class Site:
    """Stand-in listener; the test needs no port."""

    def __init__(self, *args, **kwargs):
      pass

    async def start(self):
      pass

  monkeypatch.setattr(web, 'TCPSite', Site)
  delegate = Account.from_key(bytes(range(1, 33)))
  owner = Account.from_key(bytes(range(2, 34))).address
  paths = []

  def handle(request):
    """Answer the venue's identity checks offline; the refresh token was revoked."""
    paths.append(request.url.path)
    if request.url.path == '/api/user/me':
      return httpx.Response(200, json={'wallet': owner})
    if request.url.path == '/api/user/oct/delegate':
      return httpx.Response(200, json={'list': [{'delegate': delegate.address}]})
    if request.url.path == '/auth/refresh':
      return httpx.Response(401, json={'label': 'unauthorized_error'})
    raise AssertionError('Unexpected request')

  class Offline(HttpClient):
    """The venue's HTTP pool, answered in memory; nothing reaches a network."""

    def __init__(self, *args, **kwargs):
      super().__init__(*args, **kwargs)
      self._client = httpx.AsyncClient(transport=httpx.MockTransport(handle))

  monkeypatch.setattr(core, 'HttpClient', Offline)
  sdk = MarketSDK(
    accounts={
      'example': Evedex(
        delegate_private_key='0x' + delegate.key.hex().removeprefix('0x'),
        owner_address=owner,
        api_key='TEST_API_KEY',
        login='browser',
        session_file=str(tmp_path / 'session.json'),
      )
    }
  )
  async with sdk, browser_lifetime(sdk, BrowserConfig()):
    venue = await sdk.venue('example')
    assert isinstance(venue, EvedexMarket)
    session = venue.shared.browser_session
    assert session is not None
    for _ in range(100):
      if session.login_required.__qualname__ == 'Login.announce':
        break
      await asyncio.sleep(0.01)
    login = session.login_required.__self__
    startup = login.code
    login.issued -= 1000  # The startup link expired unused.
    capsys.readouterr()

    session.store({'token': {'accessToken': 'expired', 'refreshToken': 'revoked'}})
    session.expires_at = datetime.now(timezone.utc)
    with pytest.raises(AuthError):
      await session.access_token()
    out = capsys.readouterr().out
    assert login.code != startup and f'/connect/{login.code}' in out
    assert not (tmp_path / 'session.json').exists()
    assert paths[-1] == '/auth/refresh'


@pytest.mark.asyncio
async def test_wire_names_a_session_file_held_by_another_process(tmp_path, caplog):
  """A lease held elsewhere is logged as such, with the file and holder; other entry
  failures keep the generic message and never print the exception."""
  from tribulnation.evedex.session_store import SessionStore

  path = tmp_path / 'session.json'
  holder = SessionStore(path, '0x' + '1' * 40, 'prod')
  holder.acquire()
  try:
    with pytest.raises(Exception) as held:
      SessionStore(path, '0x' + '1' * 40, 'prod').acquire()
  finally:
    holder.release()
  entry = RuntimeError('venue entry failed')
  entry.__cause__ = held.value
  failures = [entry, RuntimeError('PRIVATE_TOKEN_FIXTURE')]

  async def venue(id):
    """Fail entry twice, then stop the retry loop."""
    if failures:
      raise failures.pop(0)
    raise asyncio.CancelledError

  sdk = SimpleNamespace(venue=venue)
  login = Login('example', sdk, BrowserConfig())  # type: ignore[arg-type]
  with caplog.at_level('WARNING'), pytest.raises(asyncio.CancelledError):
    await login.wire(retry=0)
  messages = [record.getMessage() for record in caplog.records]
  assert messages == [
    'EVEDEX example: EVEDEX session file session.json is held by another process '
    f'(pid {os.getpid()}); retrying',
    'EVEDEX example: browser session not ready; retrying',
  ]
