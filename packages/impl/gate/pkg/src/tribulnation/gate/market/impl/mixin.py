"""What the venue, its exchanges and its markets share: one client, its live streams and the
reads that serve several markets."""

from dataclasses import dataclass, field
from datetime import timedelta

from typing_extensions import Mapping, Sequence
from typed_gate import Gate
from typed_gate.futures.schemas import Contract, FuturesAccount, FuturesOrder, Position
from typed_gate.spot.accounts import SpotAccount
from typed_gate.spot.schemas import CurrencyPair
from tribulnation.sdk.core import ApiError, Error, SharedReads, Subscription
from tribulnation.sdk.market import Book

from tribulnation.gate.core import Mixin, wrap_exceptions
from .account import check_perp, check_spot
from .errors import NO_ACCOUNT, error_code
from .parse import Fill

LISTING_TTL = timedelta(hours=1)
"""How long the lists of markets are reused."""
MODES_TTL = timedelta(minutes=1)
"""How long the account's modes are reused. A change made elsewhere goes unnoticed for as
long."""
FUTURES_ACCOUNT = 'futures_account'
"""`SharedReads` key of the futures account."""
POSITIONS = 'positions'
"""`SharedReads` key of the positions."""


@dataclass
class Cache:
  """Account key, reads and streams shared by everything built over one client."""

  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting the venue ID instead."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between markets and concurrent callers."""
  books: dict[str, Subscription[Book]] = field(
    default_factory=dict[str, Subscription[Book]]
  )
  """One upstream book per market, by full market ID."""
  fills: dict[str, Subscription[Fill]] = field(
    default_factory=dict[str, Subscription[Fill]]
  )
  """One upstream of the account's fills per exchange."""


@dataclass(frozen=True, kw_only=True)
class VenueMixin(Mixin):
  """The lists of markets and the account's state, shared over one client."""

  cache: Cache = field(default_factory=Cache)

  @classmethod
  @wrap_exceptions
  def new(
    cls,
    api_key: str | None = None,
    api_secret: str | None = None,
    *,
    public: bool = False,
    testnet: bool = False,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Create a market surface over a new client.

    Args:
      api_key: API key; read from `GATE_API_KEY` when omitted.
      api_secret: The key's secret; read from `GATE_API_SECRET` when omitted.
      public: Serve public data only. No credential is used or read.
      testnet: Use the testnet, which needs its own key.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.

    Raises:
      AuthError: `public` is false and a credential is missing.
    """
    client = Gate.new(
      api_key=api_key,
      api_secret=api_secret,
      public=public,
      testnet=testnet,
      validate=validate,
    )
    return cls(client=client, testnet=testnet, cache=Cache(account_id=account_id))

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else the venue ID."""
    return self.cache.account_id or self.venue_id

  async def pairs(self, *, ttl: timedelta | None) -> Mapping[str, CurrencyPair]:
    """Every pair by ID, in one request."""

    async def fetch() -> Mapping[str, CurrencyPair]:
      """One request for all."""
      rows = await self.call_gate(self.client.spot.currency_pairs)
      return {row['id']: row for row in rows}

    return await self.cache.reads.read('pairs', fetch, ttl=ttl)

  async def contracts(self, *, ttl: timedelta | None) -> Mapping[str, Contract]:
    """Every USDT contract by name, with its prices and funding, in one request."""

    async def fetch() -> Mapping[str, Contract]:
      """One request for all."""
      rows = await self.call_gate(lambda: self.client.futures.contracts('usdt'))
      return {row['name']: row for row in rows}

    return await self.cache.reads.read('contracts', fetch, ttl=ttl)

  async def spot_accounts(self, *, ttl: timedelta | None) -> Sequence[SpotAccount]:
    """The spot balance of every currency.

    Raises:
      NotImplementedError: The account is unified.
    """
    reads = self.cache.reads
    check_spot(
      await reads.read(
        'unified_mode', lambda: self.call_gate(self.client.unified.mode), ttl=MODES_TTL
      )
    )
    return await reads.read(
      'spot_accounts', lambda: self.call_gate(self.client.spot.accounts), ttl=ttl
    )

  async def futures_account(self, *, ttl: timedelta | None) -> FuturesAccount | None:
    """The account's modes and margin, `None` before its first deposit.

    Raises:
      NotImplementedError: The account is unified, or not in one-way mode.
    """

    async def fetch() -> FuturesAccount | None:
      """One request."""
      try:
        return await self.call_gate(lambda: self.client.futures.accounts('usdt'))
      except Error as exc:
        if error_code(exc) != NO_ACCOUNT:
          raise

    account = await self.cache.reads.read(FUTURES_ACCOUNT, fetch, ttl=ttl)
    if account is not None:
      check_perp(account)
    return account

  async def trading_account(self, *, ttl: timedelta | None) -> FuturesAccount:
    """The futures account, which must exist.

    Raises:
      NotImplementedError: The account is unified, or not in one-way mode.
      ApiError: There is none.
    """
    account = await self.futures_account(ttl=ttl)
    if account is None:
      self.cache.reads.forget(FUTURES_ACCOUNT)
      raise ApiError('There is no Gate futures account yet: transfer USDT to it first')
    return account

  async def positions(self, *, ttl: timedelta | None) -> Sequence[Position]:
    """The account's positions, flat ones included; none before its first deposit."""

    async def fetch() -> Sequence[Position]:
      """One request for all."""
      try:
        return await self.call_gate(lambda: self.client.futures.positions('usdt'))
      except Error as exc:
        if error_code(exc) != NO_ACCOUNT:
          raise
        return []

    return await self.cache.reads.read(POSITIONS, fetch, ttl=ttl)

  async def pending_orders(self, contract: str | None) -> Sequence[FuturesOrder]:
    """The open orders on one contract, or on all. Pages move when an order ends."""
    pages = self.client.futures.orders_paged(
      'open', settle='usdt', contract=contract, limit=100
    )
    rows = {row.get('id'): row for row in await pages.via(self.call_gate)}
    return list(rows.values())
