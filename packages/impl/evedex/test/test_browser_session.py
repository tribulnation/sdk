"""Offline ownerless login, renewal, restart, identity and credential-file boundaries."""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import asyncio
import base64
import json
import os

from eth_account import Account
from eth_account.messages import encode_defunct
import httpx
import pytest
from typed_core.http import HttpClient
from typed_evedex.core.environments import ENVIRONMENTS
from typed_evedex.core.exc import AuthError, NetworkError
from tribulnation.evedex.browser_session import (
  CHALLENGE_HOLD,
  MAX_REJECTIONS,
  BrowserSession,
)
from tribulnation.evedex.session_store import SessionHeld, SessionStore
from tribulnation.sdk.impl.accounts import load_accounts

KEY = bytes(range(1, 33))
"""Deterministic public fixture bytes; never a service credential."""
OWNER = Account.from_key(KEY)
OTHER = '0x0000000000000000000000000000000000000001'


def token(seconds=900):
  """An unsigned fixture JWT; only the mock server accepts it."""
  claims = {'exp': int(datetime.now(timezone.utc).timestamp()) + seconds}
  body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')
  return 'fixture.' + body + '.unsigned'


@asynccontextmanager
async def session_at(path, *, mismatch=False, rejected=False, refused=None, down=None):
  """Own an HTTP mock and record only requests to this in-memory server.

  `mismatch` makes `/api/user/me` name another wallet: for both identities when true,
  or only for the `'bearer'` or `'api_key'` one. `refused` answers `/auth/refresh` with that response; `down` is a list whose
  truthiness makes every request fail as unreachable while set.
  """
  requests = []

  def handle(request):
    """Return login/refresh pairs or controlled failures, never use a network."""
    requests.append(request)
    if down:
      raise httpx.ConnectError('fixture outage')
    if request.url.path == '/auth/nonce':
      return httpx.Response(200, json={'nonce': 'fixture-nonce-123456'})
    if request.url.path == '/api/user/me':
      side = 'api_key' if 'X-API-Key' in request.headers else 'bearer'
      foreign = mismatch is True or mismatch == side
      return httpx.Response(200, json={'wallet': OTHER if foreign else OWNER.address})
    if request.url.path == '/auth/refresh' and rejected:
      return httpx.Response(401, json={'label': 'unauthorized_error'})
    if request.url.path == '/auth/refresh' and refused is not None:
      return refused
    return httpx.Response(
      200, json={'token': {'accessToken': token(), 'refreshToken': 'fixture-refresh'}}
    )

  http = HttpClient()
  http._client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
  session = BrowserSession(
    account=None,
    profile=ENVIRONMENTS['demo'],
    http=http,
    expected_wallet=OWNER.address,
    api_key='TEST_API_KEY',
    storage=SessionStore(path, OWNER.address, 'demo'),
    renew_interval=0.01,
  )
  try:
    yield session, requests
  finally:
    await http.__aexit__(None, None, None)


async def connect(session):
  """Sign the issued message locally with the deterministic fixture wallet."""
  message = await session.challenge(OWNER.address)
  signature = '0x' + OWNER.sign_message(
    encode_defunct(text=message)
  ).signature.hex().removeprefix('0x')
  await session.complete(wallet=OWNER.address, signature=signature)


@pytest.mark.asyncio
async def test_login_persist_restart_and_refresh_without_owner(tmp_path, monkeypatch):
  """A restarted ownerless session recovers and renews the saved pair without SIWE."""
  monkeypatch.setenv('EVEDEX_PRIVATE_KEY', 'owner-key-must-never-be-read')
  path = tmp_path / 'session.json'
  async with session_at(path) as (session, requests):
    async with session.lifetime():
      with pytest.raises(AuthError, match='owner wallet login'):
        await session.access_token()
      await connect(session)
      assert session.account is None
      assert path.stat().st_mode & 0o777 == 0o600
      assert 'TEST_API_KEY' not in repr(session)
      assert session.tokens['refreshToken'] not in repr(session)
      session.tokens['accessToken'] = token(-1)
      session.expires_at = datetime.now(timezone.utc)
      await asyncio.gather(*(session.access_token() for _ in range(10)))
      assert len([r for r in requests if r.url.path == '/auth/refresh']) == 1
      refresh = next(r for r in requests if r.url.path == '/auth/refresh')
      assert refresh.content == b''
  async with session_at(path) as (session, requests):
    async with session.lifetime():
      assert await session.access_token()
      assert all(r.url.path != '/auth/user/sign-up' for r in requests)
      assert len(requests) == 2  # Owner JWT and API-key identity reads.


@pytest.mark.asyncio
async def test_background_refresh_and_rejected_pair(tmp_path):
  """An idle gateway refreshes; a rejected refresh clears the pair and needs login."""
  path = tmp_path / 'session.json'
  store = SessionStore(path, OWNER.address, 'demo')
  store.save({'accessToken': token(-1), 'refreshToken': 'fixture-refresh'})
  async with session_at(path) as (session, requests):
    async with session.lifetime():
      session.expires_at = datetime.now(timezone.utc)
      for _ in range(100):
        if len([r for r in requests if r.url.path == '/auth/refresh']) >= 2:
          break
        await asyncio.sleep(0.01)
      assert len([r for r in requests if r.url.path == '/auth/refresh']) >= 2
  store.save({'accessToken': token(-1), 'refreshToken': 'fixture-refresh'})
  async with session_at(path, rejected=True) as (session, requests):
    async with session.lifetime():
      assert session.tokens is None
      assert not path.exists()
      assert all(r.url.path != '/auth/user/sign-up' for r in requests)


@pytest.mark.asyncio
async def test_wrong_account_and_signature_never_persist(tmp_path):
  """Wrong owner identity and unsigned/malformed callbacks cannot install credentials."""
  path = tmp_path / 'session.json'
  async with session_at(path, mismatch=True) as (session, requests):
    with pytest.raises(AuthError, match='does not match'):
      await connect(session)
    assert session.tokens is None and not path.exists()
    with pytest.raises(AuthError, match='expired'):
      await session.complete(wallet=OWNER.address, signature='invalid')
    await session.challenge(OWNER.address)
    with pytest.raises(AuthError, match='Invalid wallet signature'):
      await session.complete(wallet=OWNER.address, signature='invalid')
    assert session.tokens is None and not path.exists()


def test_store_rejects_identity_permissions_symlinks_and_concurrent_owner(tmp_path):
  """Filesystem and account boundaries survive independent process owners."""
  path = tmp_path / 'session.json'
  store = SessionStore(path, OWNER.address, 'demo')
  store.acquire()
  try:
    with pytest.raises(
      SessionHeld,
      match=rf'session\.json is held by another process \(pid {os.getpid()}\)',
    ):
      SessionStore(path, OWNER.address, 'demo').acquire()
    store.save({'accessToken': token(), 'refreshToken': 'fixture-refresh'})
    with pytest.raises(AuthError, match='different account'):
      SessionStore(path, OTHER, 'demo').load()
    os.chmod(path, 0o644)
    with pytest.raises(AuthError, match='0600'):
      store.load()
    link = tmp_path / 'link'
    link.symlink_to(path)
    with pytest.raises(OSError):
      SessionStore(link, OWNER.address, 'demo').load()
  finally:
    store.release()


def test_config_relative_browser_session_and_explicit_mode(tmp_path):
  """The same config resolves its state path independently of process cwd."""
  path = tmp_path / 'accounts.toml'
  path.write_text("""[accounts.example]
venue = "evedex"
login = "browser"
session_file = ".state/session.json"
delegate_private_key = "fixture-reference"
owner_address = "0x0000000000000000000000000000000000000001"
api_key = "TEST_API_KEY"
""")
  account = load_accounts(path)['example']
  assert Path(account.session_file) == tmp_path / '.state/session.json'


def test_browser_constructors_share_ownerless_http_and_preserve_no_browser_mode(
  tmp_path,
):
  """The runtime session is owned once and shared by transports, never a signer."""
  from tribulnation.evedex import EvedexMarket

  market = EvedexMarket.new(
    delegate_private_key='0x' + KEY.hex(),
    owner_address=OTHER,
    api_key='TEST_API_KEY',
    session_file=str(tmp_path / 'session.json'),
  )
  shared = market.shared
  assert shared.browser_session.account is None
  assert shared.browser_session.http is shared.client.http
  assert shared.client.streams_client.conn.session is shared.browser_session
  assert shared.client.exchange_client.session is shared.browser_session
  assert len(list(shared.resources())) == 2


def refreshes(requests):
  """How many refresh requests reached the mock server."""
  return len([r for r in requests if r.url.path == '/auth/refresh'])


@pytest.mark.asyncio
@pytest.mark.parametrize(
  'refused',
  [
    httpx.Response(403, text='<html>edge challenge</html>'),
    httpx.Response(403, json={'label': 'forbidden_error'}),
    httpx.Response(401, text='transient'),
    httpx.Response(503, json={'label': 'internal_server_error'}),
  ],
)
async def test_refresh_failure_without_revocation_keeps_pair_and_backs_off(
  tmp_path, refused
):
  """Only `401 unauthorized_error` is revocation; anything else retries later."""
  path = tmp_path / 'session.json'
  store = SessionStore(path, OWNER.address, 'demo')
  store.save({'accessToken': token(-1), 'refreshToken': 'fixture-refresh'})
  async with session_at(path, refused=refused) as (session, requests):
    session.renew_interval = 60
    async with session.lifetime():
      assert session.tokens is not None and path.exists()
      assert refreshes(requests) == 1
      with pytest.raises(AuthError, match='retrying shortly'):
        await session.access_token()
      assert refreshes(requests) == 1
      session.retry_at = 0
      with pytest.raises(Exception):
        await session.access_token()
      assert refreshes(requests) == 2
      assert session.tokens['refreshToken'] == 'fixture-refresh' and path.exists()


@pytest.mark.asyncio
async def test_backoff_serves_an_unexpired_token(tmp_path):
  """Inside the refresh buffer, a failed refresh still serves the live access token."""
  path = tmp_path / 'session.json'
  async with session_at(path, refused=httpx.Response(403, text='edge')) as (
    session,
    requests,
  ):
    session.renew_interval = 60
    async with session.lifetime():
      await connect(session)
      live = session.tokens['accessToken']
      session.expires_at = datetime.now(timezone.utc) + timedelta(seconds=10)
      assert await session.access_token() == live
      assert refreshes(requests) == 1 and session.retry_at > 0
      assert await session.access_token() == live
      assert refreshes(requests) == 1
      session.retry_at = 0
      session.expires_at = datetime.now(timezone.utc)
      with pytest.raises(AuthError):
        await session.access_token()
      assert refreshes(requests) == 2
      assert session.tokens['accessToken'] == live and path.exists()


@pytest.mark.asyncio
async def test_outage_inside_the_refresh_buffer_serves_the_live_token(tmp_path):
  """A network failure inside the refresh buffer also keeps serving the token."""
  path = tmp_path / 'session.json'
  down = []
  async with session_at(path, down=down) as (session, requests):
    session.renew_interval = 60
    async with session.lifetime():
      await connect(session)
      live = session.tokens['accessToken']
      session.expires_at = datetime.now(timezone.utc) + timedelta(seconds=10)
      down.append(True)
      assert await session.access_token() == live
      assert refreshes(requests) == 1 and session.failures == 1


@pytest.mark.asyncio
async def test_revocation_inside_the_refresh_buffer_still_forgets(tmp_path):
  """A revoked refresh token clears the pair even while the access token is live."""
  path = tmp_path / 'session.json'
  asked = []
  async with session_at(path, rejected=True) as (session, requests):
    session.renew_interval = 60
    session.login_required = lambda: asked.append(True)
    async with session.lifetime():
      await connect(session)
      session.expires_at = datetime.now(timezone.utc) + timedelta(seconds=10)
      with pytest.raises(AuthError, match='owner wallet login'):
        await session.access_token()
      assert session.tokens is None and not path.exists() and asked


@pytest.mark.asyncio
async def test_startup_outage_enters_and_verifies_later(tmp_path):
  """A network failure at venue entry leaves the restored pair for a later retry."""
  path = tmp_path / 'session.json'
  store = SessionStore(path, OWNER.address, 'demo')
  store.save({'accessToken': token(), 'refreshToken': 'fixture-refresh'})
  down = [True]
  async with session_at(path, down=down) as (session, requests):
    session.renew_interval = 60
    async with session.lifetime():
      assert session.tokens is not None and session.unverified
      with pytest.raises(NetworkError):
        await session.access_token()
      down.clear()
      assert await session.access_token()
      assert not session.unverified
      assert [r.url.path for r in requests][-2:] == ['/api/user/me'] * 2


@pytest.mark.asyncio
async def test_restored_pair_of_another_wallet_is_dropped(tmp_path):
  """A restored pair of another wallet is never used: it is removed at entry, and the
  renew loop asks for a wallet login, as when the mismatch is found during renewal."""
  path = tmp_path / 'session.json'
  SessionStore(path, OWNER.address, 'demo').save(
    {'accessToken': token(), 'refreshToken': 'fixture-refresh'}
  )
  asked = []
  async with session_at(path, mismatch='bearer') as (session, requests):
    session.login_required = lambda: asked.append(True)
    async with session.lifetime():
      assert session.tokens is None and not path.exists()
      with pytest.raises(AuthError, match='owner wallet login'):
        await session.access_token()
      for _ in range(100):
        if asked:
          break
        await asyncio.sleep(0.01)
      assert asked
    assert [r.url.path for r in requests] == ['/api/user/me']


@pytest.mark.asyncio
async def test_api_key_of_another_wallet_fails_entry(tmp_path):
  """A foreign API key is a configuration error: entry fails and the pair is kept."""
  path = tmp_path / 'session.json'
  SessionStore(path, OWNER.address, 'demo').save(
    {'accessToken': token(), 'refreshToken': 'fixture-refresh'}
  )
  async with session_at(path, mismatch='api_key') as (session, _):
    with pytest.raises(AuthError, match='API key does not match'):
      async with session.lifetime():
        pytest.fail('A mismatched API key must not be entered')
  assert path.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
  ('mismatch', 'message'),
  [('bearer', 'Wallet login does not match'), ('api_key', 'API key does not match')],
)
async def test_transports_see_a_mismatch_as_an_auth_error(tmp_path, mismatch, message):
  """A restored pair that an outage left unchecked fails a later request with
  `AuthError`, whichever identity is foreign."""
  path = tmp_path / 'session.json'
  SessionStore(path, OWNER.address, 'demo').save(
    {'accessToken': token(), 'refreshToken': 'fixture-refresh'}
  )
  down = [True]
  async with session_at(path, mismatch=mismatch, down=down) as (session, _):
    session.renew_interval = 60
    async with session.lifetime():
      down.clear()
      with pytest.raises(AuthError, match=message):
        await session.access_token()


@pytest.mark.asyncio
async def test_entry_fails_while_another_owner_holds_the_session(tmp_path):
  """A held session file fails entry with `AuthError`; its cause tells the gateway why."""
  path = tmp_path / 'session.json'
  holder = SessionStore(path, OWNER.address, 'demo')
  holder.acquire()
  try:
    async with session_at(path) as (session, _):
      with pytest.raises(AuthError, match='held by another process') as error:
        async with session.lifetime():
          pytest.fail('A held session must not be entered')
      assert isinstance(error.value.__cause__, SessionHeld)
  finally:
    holder.release()


@pytest.mark.asyncio
async def test_logged_out_renewal_keeps_asking_for_login(tmp_path):
  """Without a session, the renew loop calls the login hook, which rate-limits."""
  path = tmp_path / 'session.json'
  asked = []
  async with session_at(path) as (session, requests):
    session.login_required = lambda: asked.append(True)
    async with session.lifetime():
      for _ in range(100):
        if len(asked) >= 2:
          break
        await asyncio.sleep(0.01)
    assert len(asked) >= 2 and not requests


@pytest.mark.asyncio
async def test_pending_challenge_cannot_be_reset_by_another_wallet(tmp_path):
  """The owner's pending challenge is reused, and another wallet must wait."""
  path = tmp_path / 'session.json'
  async with session_at(path) as (session, requests):
    message = await session.challenge(OWNER.address)
    assert await session.challenge(OWNER.address) == message
    with pytest.raises(AuthError, match='in progress'):
      await session.challenge(OTHER)
    assert len([r for r in requests if r.url.path == '/auth/nonce']) == 1
    session.challenged_at -= CHALLENGE_HOLD
    assert await session.challenge(OTHER) != message
    with pytest.raises(AuthError, match='expired'):
      await session.complete(wallet=OWNER.address, signature='0x00')


async def refresh_expired(session):
  """One refresh attempt on an expired access token, past any back-off."""
  session.retry_at = 0
  session.expires_at = datetime.now(timezone.utc)
  with pytest.raises(Exception):
    await session.access_token()


@pytest.mark.asyncio
async def test_repeated_rejections_of_an_expired_pair_ask_for_login(tmp_path):
  """A refresh rejected without a recognized revocation, a few times in a row with the
  access token expired, is a dead pair: it is removed and a login link is requested."""
  path = tmp_path / 'session.json'
  SessionStore(path, OWNER.address, 'demo').save(
    {'accessToken': token(-1), 'refreshToken': 'fixture-refresh'}
  )
  asked = []
  refused = httpx.Response(403, json={'label': 'forbidden_error'})
  async with session_at(path, refused=refused) as (session, requests):
    session.renew_interval = 60
    session.login_required = lambda: asked.append(True)
    async with session.lifetime():
      assert refreshes(requests) == 1 and session.tokens is not None
      for _ in range(MAX_REJECTIONS - 2):
        await refresh_expired(session)
      assert session.tokens is not None and path.exists() and not asked
      await refresh_expired(session)
      assert refreshes(requests) == MAX_REJECTIONS
      assert session.tokens is None and not path.exists() and asked
      with pytest.raises(AuthError, match='owner wallet login'):
        await session.access_token()
      assert refreshes(requests) == MAX_REJECTIONS


@pytest.mark.asyncio
async def test_rejection_count_restarts_on_outage_and_skips_unexpired_tokens(tmp_path):
  """A network failure breaks the streak, and a rejection while the access token is
  still valid is not counted."""
  path = tmp_path / 'session.json'
  SessionStore(path, OWNER.address, 'demo').save(
    {'accessToken': token(-1), 'refreshToken': 'fixture-refresh'}
  )
  down = []
  refused = httpx.Response(401, text='transient')
  async with session_at(path, refused=refused, down=down) as (session, requests):
    session.renew_interval = 60
    async with session.lifetime():
      assert session.rejections == 1
      for _ in range(MAX_REJECTIONS - 2):
        await refresh_expired(session)
      down.append(True)
      await refresh_expired(session)
      down.clear()
      assert session.rejections == 0
      for _ in range(MAX_REJECTIONS - 1):
        await refresh_expired(session)
      session.retry_at = 0
      session.expires_at = datetime.now(timezone.utc) + timedelta(seconds=10)
      assert await session.access_token() == session.tokens['accessToken']
      assert refreshes(requests) == 2 * MAX_REJECTIONS  # Includes the failed one.
      assert session.rejections == MAX_REJECTIONS - 1
      assert session.tokens is not None and path.exists()
