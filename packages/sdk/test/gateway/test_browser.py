"""Browser capabilities, origin boundaries, no-token responses and listener lifetime."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
import time

from aiohttp.test_utils import TestClient, TestServer
import pytest
from tribulnation.sdk.gateway.browser import Login, login_app, browser_lifetime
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
