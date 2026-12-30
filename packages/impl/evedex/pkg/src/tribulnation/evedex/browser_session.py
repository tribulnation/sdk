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
from typed_evedex.core.exc import AuthError, Error
from typed_evedex.core.wire import unwrap

from .session_store import SessionHeld, SessionStore

log = logging.getLogger(__name__)

CHALLENGE_TTL = 300
"""Seconds a signed challenge stays acceptable."""
CHALLENGE_HOLD = 60
"""Seconds a pending challenge is kept before a different wallet may replace it."""
MAX_BACKOFF = 300
"""Upper bound, in seconds, between refresh attempts after a failure."""
MAX_REJECTIONS = 3
"""Consecutive refresh rejections, with the access token expired, after which the pair
is treated as dead even though none of them was a recognized revocation."""


class WrongWallet(Exception):
  """The owner session belongs to a different exchange wallet. Callers get an `AuthError`."""


class WrongApiKey(Exception):
  """The configured API key belongs to a different exchange wallet. Callers get an
  `AuthError`."""


def revoked(error: AuthError) -> bool:
  """Whether `/auth/refresh` rejected the refresh token itself.

  EVEDEX answers a logged-out or revoked refresh token with `401` labelled
  `unauthorized_error` (its Auth OpenAPI and a demo logout check). Any other `401`/`403`,
  such as a CDN challenge page or a `forbidden_error`, is not proof of revocation.
  """
  return (
    bool(error.args) and error.args[0] == 401 and error.code == 'unauthorized_error'
  )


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
  failures: int = field(default=0, init=False, repr=False)
  """Consecutive refresh attempts that failed without a revocation."""
  rejections: int = field(default=0, init=False, repr=False)
  """Consecutive refreshes the server rejected (`AuthError`) while the access token
  had already expired; see `MAX_REJECTIONS`."""
  retry_at: float = field(default=0, init=False, repr=False)
  """Monotonic time before which no new refresh is attempted after a failure."""
  unverified: bool = field(default=False, init=False, repr=False)
  """A restored pair whose owner/API-key identity has not been checked yet."""

  async def sign_in(self):
    """Request user interaction without ever falling back to an owner key."""
    self.login_required()
    raise AuthError('EVEDEX needs owner wallet login; open the gateway login page')

  async def identity(self, access: str):
    """Require the owner session and configured API key to identify the same wallet.

    Raises:
      WrongWallet: The owner session is of another wallet.
      WrongApiKey: The API key is of another wallet.
    """
    checks: tuple[tuple[dict[str, str], WrongWallet | WrongApiKey], ...] = (
      (
        {'Authorization': f'Bearer {access}'},
        WrongWallet('Wallet login does not match the configured EVEDEX API account'),
      ),
      (
        {'X-API-Key': self.api_key},
        WrongApiKey('EVEDEX API key does not match the configured exchange wallet'),
      ),
    )
    for headers, mismatch in checks:
      response = await self.http.request(
        'GET', self.profile.exchange_url + '/api/user/me', headers=headers
      )
      me: dict[str, Any] = unwrap(response)
      wallet = me.get('wallet')
      if not isinstance(wallet, str) or wallet.lower() != self.expected_wallet.lower():
        raise mismatch

  async def challenge(self, wallet: str) -> str:
    """Create the exact expiring message this browser wallet must sign.

    A pending challenge is returned again to the same wallet while it is valid, and a
    different wallet may replace it only after `CHALLENGE_HOLD` seconds, so a leaked
    link cannot keep invalidating the owner's pending signature.
    """
    async with self.lock:
      if self.tokens is not None:
        raise AuthError(
          'Already connected; restart with the saved session removed to replace it'
        )
      age = time.monotonic() - self.challenged_at
      if self.message is not None and self.nonce is not None:
        if self.challenged_wallet == wallet.lower() and age < CHALLENGE_TTL - 60:
          return self.message
        if age < CHALLENGE_HOLD:
          raise AuthError('Another login is in progress; retry in a minute')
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
        or time.monotonic() - self.challenged_at > CHALLENGE_TTL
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
      try:
        await self.identity(payload['token']['accessToken'])
      except (WrongWallet, WrongApiKey) as error:
        raise AuthError(*error.args) from error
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
    """Refresh without a signature; only a revoked refresh token needs browser login.

    A `401 unauthorized_error` from `/auth/refresh` (see `revoked`) clears the pair from
    memory and disk. Any other failure, including other `401`/`403` answers and network
    or `5xx` errors, keeps the pair and backs off. While the current access token has
    not expired it is still served, by the failed attempt itself and until `retry_at`;
    an expired one makes the attempt raise and then fails fast without another request.

    A pair whose refresh is rejected with some other `AuthError` `MAX_REJECTIONS` times in
    a row, each time with the access token already expired, can never be used again, so
    it is cleared as well and a wallet login is requested. A success or any failure that
    is not an `AuthError` (a network or server error) restarts that count.
    """
    if self.tokens is None:
      await self.sign_in()
      return
    if time.monotonic() < self.retry_at:
      if self.live():
        return
      raise AuthError('EVEDEX session refresh failed; retrying shortly')
    try:
      payload = await self.post('/auth/refresh', bearer=self.tokens['refreshToken'])
    except AuthError as error:
      if revoked(error):
        self.failures, self.rejections = 0, 0
        self.forget()
        await self.sign_in()
      self.back_off()
      if self.expired():
        self.rejections += 1
        if self.rejections >= MAX_REJECTIONS:
          log.error(
            'EVEDEX session refresh rejected %d times in a row with the access token '
            'expired; session removed, wallet login needed',
            self.rejections,
          )
          self.failures, self.rejections, self.retry_at = 0, 0, 0
          self.forget()
          await self.sign_in()
      if self.live():
        log.warning(
          'EVEDEX session refresh rejected; serving the unexpired access token'
        )
        return
      raise
    except Error:
      self.rejections = 0
      self.back_off()
      if self.live():
        log.warning('EVEDEX session refresh failed; serving the unexpired access token')
        return
      raise
    else:
      self.failures, self.rejections, self.retry_at = 0, 0, 0
      self.store(payload)

  def expired(self) -> bool:
    """Whether the current access token is past its `exp` claim."""
    return self.expires_at is not None and datetime.now(timezone.utc) >= self.expires_at

  def live(self) -> bool:
    """Whether the current access token has a known `exp` claim still in the future."""
    return self.expires_at is not None and not self.expired()

  def back_off(self):
    """Delay the next refresh attempt, doubling up to `MAX_BACKOFF`."""
    delay = min(MAX_BACKOFF, self.renew_interval * 2**self.failures)
    self.failures += 1
    self.retry_at = time.monotonic() + delay

  async def access_token(self) -> str:
    """A usable access token; a pair restored from disk is identity-checked first."""
    try:
      return await self.checked_token()
    except (WrongWallet, WrongApiKey) as error:
      raise AuthError(*error.args) from error

  async def checked_token(self) -> str:
    """`access_token`, telling a mismatched wallet from a mismatched API key.

    Raises:
      WrongWallet: The restored pair is of another wallet.
      WrongApiKey: The API key is of another wallet.
    """
    access = await super().access_token()
    if self.unverified:
      await self.identity(access)
      self.unverified = False
    return access

  async def renew(self):
    """Keep live streams supplied with a renewable session even without REST traffic,
    and keep asking for a wallet login (`login_required`, which rate-limits itself)
    while there is no session."""
    while True:
      await asyncio.sleep(self.renew_interval)
      if self.tokens is None:
        self.login_required()
      else:
        try:
          await self.checked_token()
        except WrongWallet:
          self.forget()
          log.error(
            'EVEDEX saved session belongs to another wallet; wallet login needed'
          )
          self.login_required()
        except WrongApiKey:
          log.error(
            'EVEDEX API key belongs to another wallet; fix the account configuration'
          )
        except Exception:
          # Never serialize a venue exception: it may contain a response body.
          log.warning(
            'EVEDEX session renewal needs attention; retrying or awaiting wallet login'
          )

  def forget(self):
    """Drop the pair from memory and disk."""
    self.tokens = None
    self.unverified = False
    self.storage.clear()

  @asynccontextmanager
  async def lifetime(self):
    """Lease the file, recover its pair, and own the refresh task."""
    # websockets DEBUG logs serialize subscription frames containing the JWT.
    logging.getLogger('websockets.client').setLevel(logging.WARNING)
    try:
      self.storage.acquire()
    except SessionHeld as error:
      raise AuthError(*error.args) from error
    try:
      pair = self.storage.load()
      if pair is not None:
        super().store({'token': pair})
        self.unverified = True
        try:
          await self.checked_token()
        except WrongWallet:
          # Same recovery as in `renew`: drop the foreign pair and enter, so the
          # gateway's login link can replace it without deleting the file by hand.
          self.forget()
          log.error(
            'EVEDEX saved session belonged to another wallet; removed, wallet login '
            'needed'
          )
        except WrongApiKey as error:
          # A configuration error that no login can fix: fail entry, keep the pair.
          log.error(
            'EVEDEX API key belongs to another wallet; fix the account configuration'
          )
          raise AuthError(*error.args) from error
        except Exception:
          # A revoked pair is already cleared and waits for wallet login; an outage
          # leaves the pair, still unverified, for the renew loop to retry instead
          # of failing venue entry.
          if self.tokens is not None:
            log.warning('EVEDEX saved session not usable yet; retrying in background')
      task = asyncio.create_task(self.renew())
      try:
        yield
      finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    finally:
      self.storage.release()
