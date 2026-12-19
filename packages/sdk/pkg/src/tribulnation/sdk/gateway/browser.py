"""Gateway-owned wallet login, with bounded one-time links and no token responses."""

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing_extensions import TYPE_CHECKING, Awaitable, Callable, cast
from urllib.parse import urlsplit
import asyncio
import html
import logging
import secrets
import time

from aiohttp import web
from tribulnation.sdk import MarketSDK
from .config import BrowserConfig

if TYPE_CHECKING:
  from tribulnation.evedex.browser_session import BrowserSession

log = logging.getLogger(__name__)
LINK_TTL = 900
"""Seconds a printed login link stays valid."""
ANNOUNCE_EVERY = 300
"""Seconds before the same login link is printed again."""


@dataclass
class Login:
  """Resolve one lazy SDK venue without blocking the browser listener's startup."""

  id: str
  sdk: MarketSDK
  config: BrowserConfig
  code: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
  issued: float = field(default_factory=time.monotonic)
  used: bool = False
  announced: float | None = None
  """When the current link was last printed; `None` if it never was."""
  session: 'BrowserSession | None' = field(default=None, repr=False)
  lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

  def announce(self):
    """Print a live setup link: a new one if the last was used or expired, and the same
    one at most once every `ANNOUNCE_EVERY` seconds, since every write or renewal
    attempt without a session asks again."""
    now = time.monotonic()
    if self.used or now - self.issued > LINK_TTL:
      self.code, self.issued, self.used = secrets.token_urlsafe(32), now, False
    elif self.announced is not None and now - self.announced < ANNOUNCE_EVERY:
      return
    self.announced = now
    print(
      f'EVEDEX {self.id}: wallet login {self.config.origin}/connect/{self.code}',
      flush=True,
    )

  async def resolve(self) -> 'BrowserSession':
    """Borrow the venue's session, whose HTTP pool and renewal task the SDK owns, and
    make it announce a fresh link whenever it needs another wallet login."""
    async with self.lock:
      if self.session is None:
        from tribulnation.evedex import EvedexMarket

        venue = await self.sdk.venue(self.id)
        if not isinstance(venue, EvedexMarket) or venue.shared.browser_session is None:
          raise ValueError('Account has no browser session')
        self.session = venue.shared.browser_session
        self.session.login_required = self.announce
      return self.session

  async def wire(self, retry: float = 30):
    """Enter the venue at gateway start, so its session renews and can announce a
    fresh link after a later revocation even if nobody opens the page this run.

    Retries in the background, up to every 5 minutes, while entry fails.
    """
    delay = retry
    while True:
      try:
        await self.resolve()
        return
      except asyncio.CancelledError:
        raise
      except Exception as error:
        held = lease_held(error)
        if held is not None:
          # Our own message: the file name and the holder's pid, nothing from a venue.
          message = str(held.args[0]).removeprefix('EVEDEX ')
          log.warning('EVEDEX %s: %s; retrying', self.id, message)
        else:
          # Never serialize a venue exception: it may contain a response body.
          log.warning('EVEDEX %s: browser session not ready; retrying', self.id)
      await asyncio.sleep(delay)
      delay = min(delay * 2, 300)


def lease_held(error: BaseException) -> 'BaseException | None':
  """The `SessionHeld` behind a failed venue entry, if another process holds the
  session file: searched through causes, contexts and exception groups."""
  try:
    from tribulnation.evedex.session_store import SessionHeld
  except ImportError:
    return None
  pending: list[BaseException] = [error]
  seen: set[int] = set()
  while pending:
    item = pending.pop()
    if id(item) in seen:
      continue
    seen.add(id(item))
    if isinstance(item, SessionHeld):
      return item
    group: object = getattr(item, 'exceptions', None)  # An exception group (3.11+).
    if isinstance(group, tuple):
      members = cast('tuple[object, ...]', group)
      pending.extend(e for e in members if isinstance(e, BaseException))
    pending.extend(e for e in (item.__cause__, item.__context__) if e is not None)
  return None


def login_app(logins: list[Login], config: BrowserConfig) -> web.Application:
  """Serve setup only to the configured Host/Origin and a live random capability."""
  authority = urlsplit(config.origin).netloc

  @web.middleware
  async def guard(
    request: web.Request,
    handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
  ) -> web.StreamResponse:
    """Reject foreign origins, rebinding hosts and expired/reused setup capabilities."""
    if request.host != authority or (
      request.method == 'POST' and request.headers.get('Origin') != config.origin
    ):
      raise web.HTTPForbidden(text='Unexpected login origin')
    code = request.match_info.get('code', '')
    login = next(
      (item for item in logins if secrets.compare_digest(item.code, code)), None
    )
    if login is None or login.used or time.monotonic() - login.issued > LINK_TTL:
      raise web.HTTPNotFound(
        text='Login link expired; use the current gateway log link'
      )
    try:
      response = await handler(request)
    except (web.HTTPException, asyncio.CancelledError):
      raise
    except Exception:
      # Neither upstream exception bodies nor signed request bodies reach logs/UI.
      response = web.json_response(
        {'error': 'Login failed. Check your account and wallet, then retry.'},
        status=400,
      )
    response.headers.update(
      {
        'Cache-Control': 'no-store',
        'Referrer-Policy': 'no-referrer',
        'X-Content-Type-Options': 'nosniff',
        'X-Frame-Options': 'DENY',
      }
    )
    return response

  def selected(request: web.Request) -> Login:
    """The capability was validated before the route handler runs."""
    code = request.match_info['code']
    return next(item for item in logins if secrets.compare_digest(item.code, code))

  async def page(request: web.Request) -> web.Response:
    """Render the tiny self-contained wallet page; no third-party scripts or assets."""
    from .login_page import render

    nonce = secrets.token_urlsafe(24)
    response = web.Response(
      text=render(html.escape(selected(request).id), nonce), content_type='text/html'
    )
    response.headers['Content-Security-Policy'] = (
      f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    )
    return response

  async def challenge(request: web.Request) -> web.Response:
    """Return the exact SIWE message; tokens never pass through the browser."""
    session = await selected(request).resolve()
    body = await request.json()
    wallet = body.get('wallet')
    from eth_utils.address import is_address

    if not isinstance(wallet, str) or not is_address(wallet):
      raise web.HTTPBadRequest(text='Choose an Ethereum wallet')
    message = await session.challenge(wallet)
    return web.json_response(
      {
        'message': message,
        'chainId': session.profile.chain_id,
        'account': session.expected_wallet,
      }
    )

  async def complete(request: web.Request) -> web.Response:
    """Consume a signature, saving the pair only after both account checks pass."""
    login = selected(request)
    session = await login.resolve()
    body = await request.json()
    if not isinstance(body.get('wallet'), str) or not isinstance(
      body.get('signature'), str
    ):
      raise web.HTTPBadRequest(text='Missing wallet signature')
    await session.complete(wallet=body['wallet'], signature=body['signature'])
    login.used = True
    return web.json_response({'connected': True})

  async def status(request: web.Request) -> web.Response:
    """Expose connection state without session credentials."""
    session = await selected(request).resolve()
    return web.json_response({'connected': session.tokens is not None})

  app = web.Application(middlewares=[guard], client_max_size=16_384)
  app.router.add_get('/connect/{code}', page)
  app.router.add_get('/connect/{code}/status', status)
  app.router.add_post('/connect/{code}/challenge', challenge)
  app.router.add_post('/connect/{code}/complete', complete)
  return app


@asynccontextmanager
async def browser_lifetime(sdk: MarketSDK, config: BrowserConfig):
  """Start before constructing authenticated venues; close before the SDK exits."""
  from tribulnation.sdk.impl.accounts import Evedex

  logins = [
    Login(id, sdk, config)
    for id, account in sdk.accounts.items()
    if isinstance(account, Evedex) and account.login == 'browser'
  ]
  if not logins:
    yield
    return
  runner = web.AppRunner(login_app(logins, config), access_log=None, shutdown_timeout=1)
  await runner.setup()
  try:
    await web.TCPSite(runner, config.host, config.port).start()
    for login in logins:
      login.announce()
    print(
      f'VM access: ssh -N -L {config.port}:{config.host}:{config.port} user@your-vm',
      flush=True,
    )
    tasks = [asyncio.create_task(login.wire()) for login in logins]
    try:
      yield
    finally:
      for task in tasks:
        task.cancel()
      await asyncio.gather(*tasks, return_exceptions=True)
  finally:
    await runner.cleanup()
