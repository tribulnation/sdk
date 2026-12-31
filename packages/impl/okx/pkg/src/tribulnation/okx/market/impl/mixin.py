"""What the venue, its exchanges and its markets share: one client, its instruments and
the account's reads."""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
import asyncio

from typing_extensions import Literal, Mapping, Sequence
from typed_okx import OKX
from typed_okx.account.config import AccountConfig
from typed_okx.account.instruments import AccountInstrument
from typed_okx.account.leverage_info import LeverageInfo
from typed_okx.account.positions import Position
from typed_okx.core import Site
from typed_okx.public.position_tiers import PositionTier
from typed_okx.schemas import AccountBalance
from typed_okx.streams.trade.orders import OrderUpdate
from typed_okx.trade.schemas import Order
from tribulnation.sdk.core import SharedReads, Subscription
from tribulnation.sdk.market import Book

from tribulnation.okx.core import Mixin, wrap_exceptions
from .instruments import ExchangeId, Instrument, Listing, perp_listing, spot_listing

INSTRUMENTS_TTL = timedelta(hours=1)
"""How long the lists of instruments are reused."""
CONFIG_TTL = timedelta(minutes=5)
"""How long the account's modes are reused. A change made elsewhere goes unnoticed for as
long."""

CONFIG = 'config'
"""`SharedReads` key of the account's configuration."""
BALANCE = 'balance'
"""`SharedReads` key of the trading account's balance."""
POSITIONS = 'positions'
"""`SharedReads` key of the open positions."""
PENDING_ORDERS = 'pending_orders'
"""`SharedReads` key of the open orders."""
LEVERAGE = 'leverage'
"""First part of the `SharedReads` key of a market's leverage: `(LEVERAGE, <market ID>)`."""

ACCOUNT_INSTRUMENTS = 'account_instruments'
"""First part of the `SharedReads` key of the account's own instruments, with what is left
of its limits: `(ACCOUNT_INSTRUMENTS, <type>)`."""

BookChannel = Literal['books', 'bbo-tbt']
"""OKX's channels of 400 levels, and of the best bid and ask."""


@dataclass
class Cache:
  """Account key, reads and streams shared by everything built over one client."""

  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting the venue ID instead."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between markets and concurrent callers."""
  books: dict[tuple[str, BookChannel], Subscription[Book]] = field(
    default_factory=dict[tuple[str, BookChannel], Subscription[Book]]
  )
  """One upstream per instrument and channel: the client refuses a second one."""
  orders: Subscription[OrderUpdate] | None = None
  """The account's one upstream of order events."""


@dataclass(frozen=True, kw_only=True)
class VenueMixin(Mixin):
  """Instruments and account reads, shared over one client."""

  cache: Cache = field(default_factory=Cache)

  @classmethod
  @wrap_exceptions
  def new(
    cls,
    api_key: str | None = None,
    api_secret: str | None = None,
    passphrase: str | None = None,
    *,
    public: bool = False,
    site: Site = 'global',
    demo: bool = False,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Create a market surface over a new client.

    Args:
      api_key: API key; read from `OKX_API_KEY` when omitted.
      api_secret: The key's secret; read from `OKX_API_SECRET` when omitted.
      passphrase: The key's passphrase; read from `OKX_PASSPHRASE` when omitted.
      public: Serve public data only. No credential is used or read.
      site: Where the account was registered. A key only works on its own site.
      demo: Use demo trading, which needs its own key.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.

    Raises:
      AuthError: `public` is false and a credential is missing.
    """
    client = OKX.new(
      api_key=api_key,
      api_secret=api_secret,
      passphrase=passphrase,
      public=public,
      site=site,
      demo=demo,
      validate=validate,
    )
    return cls(client=client, demo=demo, cache=Cache(account_id=account_id))

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else the venue ID."""
    return self.cache.account_id or self.venue_id

  async def listing(self, exchange: ExchangeId, *, refetch: bool = False) -> Listing:
    """An exchange's instruments, at most `INSTRUMENTS_TTL` old.

    The lists are OKX's public ones: equal on every site, they do not say what an account
    may trade.

    Args:
      refetch: Ask OKX again.
    """
    public = self.client.public

    async def spot() -> Listing:
      """One request for every pair."""
      return spot_listing(await self.call_okx(lambda: public.instruments('SPOT')))

    async def perp() -> Listing:
      """One request for the swaps and one for the futures."""
      swaps, futures = await asyncio.gather(
        self.call_okx(lambda: public.instruments('SWAP')),
        self.call_okx(lambda: public.instruments('FUTURES')),
      )
      return perp_listing([*swaps, *futures])

    return await self.cache.reads.read(
      ('listing', exchange),
      spot if exchange == 'spot' else perp,
      ttl=None if refetch else INSTRUMENTS_TTL,
    )

  async def account_config(self) -> AccountConfig:
    """The account's modes and settings, at most `CONFIG_TTL` old."""
    return await self.cache.reads.read(
      CONFIG, lambda: self.only_row(self.client.account.config), ttl=CONFIG_TTL
    )

  async def account_balance(self, *, ttl: timedelta | None) -> AccountBalance:
    """The trading account's balance, every currency in `details`."""
    return await self.cache.reads.read(
      BALANCE, lambda: self.only_row(self.client.account.balance), ttl=ttl
    )

  async def account_positions(self, *, ttl: timedelta | None) -> Sequence[Position]:
    """The account's open positions, every instrument."""
    return await self.cache.reads.read(
      POSITIONS, lambda: self.call_okx(self.client.account.positions), ttl=ttl
    )

  async def pending_orders(self, *, ttl: timedelta | None) -> Sequence[Order]:
    """The account's open orders, every instrument."""

    async def fetch() -> Sequence[Order]:
      """Every page."""
      return await self.client.trade.orders_pending_paged().via(self.call_okx)

    return await self.cache.reads.read(PENDING_ORDERS, fetch, ttl=ttl)

  async def mark_prices(
    self, inst_type: Literal['SWAP', 'FUTURES'], *, ttl: timedelta | None
  ) -> Mapping[str, Decimal]:
    """The mark price of every contract of a type that has one, by instrument ID."""

    async def fetch() -> Mapping[str, Decimal]:
      """One request for all."""
      rows = await self.call_okx(lambda: self.client.public.mark_price(inst_type))
      return {row['instId']: row['markPx'] for row in rows if row['markPx'] != ''}

    return await self.cache.reads.read(('marks', inst_type), fetch, ttl=ttl)

  async def account_instruments(
    self, inst_type: Literal['SWAP', 'FUTURES'], *, ttl: timedelta | None
  ) -> Sequence[AccountInstrument]:
    """The account's own instruments of a type, with what is left of its limits."""
    return await self.cache.reads.read(
      (ACCOUNT_INSTRUMENTS, inst_type),
      lambda: self.call_okx(lambda: self.client.account.instruments(inst_type)),
      ttl=ttl,
    )

  async def position_tiers(
    self, inst_type: Literal['SWAP', 'FUTURES'], family: str
  ) -> Sequence[PositionTier]:
    """A family's leverage tiers in cross margin, at most `INSTRUMENTS_TTL` old."""
    return await self.cache.reads.read(
      ('tiers', inst_type, family),
      lambda: self.call_okx(
        lambda: self.client.public.position_tiers(
          inst_type, td_mode='cross', inst_family=family
        )
      ),
      ttl=INSTRUMENTS_TTL,
    )

  async def cross_leverage(
    self, id: str, *, ttl: timedelta | None
  ) -> Sequence[LeverageInfo]:
    """A contract's leverage in cross margin: one row, or one per side."""
    return await self.cache.reads.read(
      (LEVERAGE, id),
      lambda: self.call_okx(
        lambda: self.client.account.leverage_info(inst_id=id, mgn_mode='cross')
      ),
      ttl=ttl,
    )


@dataclass(frozen=True, kw_only=True)
class OkxMarketBase(VenueMixin):
  """One market of either exchange."""

  instrument: Instrument
  """The instrument as it was when the market was opened. Its ID and units do not change;
  `current` has the rules in force."""

  @property
  def market_id(self) -> str:
    """OKX's instrument ID."""
    return self.instrument.id

  @property
  def exchange_id(self) -> ExchangeId:
    """`spot` or `perp`."""
    return self.instrument.kind

  async def current(self, *, refetch: bool = False) -> Instrument:
    """The instrument, at most `INSTRUMENTS_TTL` old.

    Raises:
      ValueError: OKX no longer lists it.
    """
    return (await self.listing(self.exchange_id, refetch=refetch)).get(self.market_id)
