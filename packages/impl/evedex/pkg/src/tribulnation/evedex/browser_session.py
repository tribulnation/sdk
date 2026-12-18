"""Ownerless EVEDEX login, identity validation and persistent automatic renewal."""

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing_extensions import Any, Callable
import asyncio
import logging
import time

from eth_account import Account
from eth_account.messages import encode_defunct
from typed_evedex.core.auth import Session, Tokens, siwe_message
from pydantic import TypeAdapter, ValidationError
from typed_evedex.core.exc import AuthError
from typed_evedex.core.wire import unwrap

from .session_store import SessionStore

log = logging.getLogger(__name__)


@dataclass(kw_only=True)
class BrowserSession(Session):
  """A session may authenticate streams, but can never sign owner actions."""

  expected_wallet: str
  api_key: str = field(repr=False)
  storage: SessionStore = field(repr=False)
  message: str | None = field(default=None, init=False, repr=False)
  nonce: str | None = field(default=None, init=False, repr=False)
  challenged_wallet: str | None = field(default=None, init=False)
  challenged_at: float = field(default=0, init=False)
  login_required: Callable[[], None] = field(default=lambda: None, repr=False)
  renew_interval: float = 15
  """Seconds between freshness checks; network failures retain the saved pair."""

  async def sign_in(self):
    """Request user interaction without ever falling back to an owner key."""
    self.login_required()
    raise AuthError('EVEDEX needs owner wallet login; open the gateway login page')

  async def identity(self, access: str):
    """Require the owner session and configured API key to identify the same wallet."""
    for headers in ({'Authorization': f'Bearer {access}'}, {'X-API-Key': self.api_key}):
      response = await self.http.request(
        'GET', self.profile.exchange_url + '/api/user/me', headers=headers
      )
      me: dict[str, Any] = unwrap(response)
      wallet = me.get('wallet')
      if not isinstance(wallet, str) or wallet.lower() != self.expected_wallet.lower():
        raise AuthError('Wallet login does not match the configured EVEDEX API account')

  async def challenge(self, wallet: str) -> str:
    """Create the exact expiring message this browser wallet must sign."""
    async with self.lock:
      if self.tokens is not None:
        raise AuthError(
          'Already connected; restart with the saved session removed to replace it'
        )
      response = await self.http.request('GET', self.profile.auth_url + '/auth/nonce')
      nonce: str = unwrap(response)['nonce']
      self.nonce = nonce
      self.message = siwe_message(
        address=wallet,
        chain_id=self.profile.chain_id,
        nonce=nonce,
        issued_at=datetime.now(timezone.utc),
      )
      self.challenged_at = time.monotonic()
      self.challenged_wallet = wallet.lower()
      return self.message

  async def complete(self, *, wallet: str, signature: str):
    """Validate the signed challenge and token identity before persisting a session."""
    async with self.lock:
      if (
        self.message is None
        or self.nonce is None
        or self.challenged_wallet != wallet.lower()
        or time.monotonic() - self.challenged_at > 300
      ):
        raise AuthError('Login request expired; reconnect your wallet')
      try:
        recovered = Account.recover_message(
          encode_defunct(text=self.message), signature=signature
        )
      except (ValueError, TypeError):
        raise AuthError('Invalid wallet signature') from None
      # The account wallet can be a smart account; the signing EOA is verified
      # separately here, and the server's account mapping is checked below.
      if recovered.lower() != wallet.lower():
        raise AuthError('Wallet signature does not match the login wallet')
      nonce, message = self.nonce, self.message
      self.nonce = self.message = None
      payload = await self.post(
        '/auth/user/sign-up',
        json={
          'wallet': wallet,
          'nonce': nonce,
          'message': message,
          'signature': signature,
        },
      )
      await self.identity(payload['token']['accessToken'])
      self.store(payload)

  def store(self, payload: Any):
    """Persist the returned pair before exposing it to transports."""
    try:
      pair = TypeAdapter(Tokens).validate_python(payload['token'])
      if not all(pair.values()):
        raise ValueError
    except (ValidationError, ValueError, TypeError, KeyError):
      raise AuthError('EVEDEX returned an invalid token pair') from None
    self.storage.save(pair)
    super().store(payload)

  async def refresh(self):
    """Refresh without a signature; rejected credentials require browser login."""
    if self.tokens is None:
      await self.sign_in()
    else:
      try:
        payload = await self.post('/auth/refresh', bearer=self.tokens['refreshToken'])
      except AuthError:
        self.tokens = None
        self.storage.clear()
        await self.sign_in()
      else:
        self.store(payload)

  async def renew(self):
    """Keep live streams supplied with a renewable session even without REST traffic."""
    while True:
      await asyncio.sleep(self.renew_interval)
      if self.tokens is not None:
        try:
          await self.access_token()
        except Exception:
          # Never serialize a venue exception: it may contain a response body.
          log.warning(
            'EVEDEX session renewal needs attention; retrying or awaiting wallet login'
          )

  @asynccontextmanager
  async def lifetime(self):
    """Lease the file, recover its pair, and own the refresh task."""
    # websockets DEBUG logs serialize subscription frames containing the JWT.
    logging.getLogger('websockets.client').setLevel(logging.WARNING)
    self.storage.acquire()
    try:
      pair = self.storage.load()
      if pair is not None:
        super().store({'token': pair})
        try:
          access = await self.access_token()
        except AuthError:
          pass
        else:
          await self.identity(access)
      task = asyncio.create_task(self.renew())
      try:
        yield
      finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    finally:
      self.storage.release()
