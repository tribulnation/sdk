"""What the venue, its exchanges and its markets share: one client, the lists of markets
and the live books."""

from dataclasses import dataclass, field
from datetime import timedelta

from typing_extensions import Literal, Mapping
from typed_gate import Gate
from typed_gate.futures.schemas import Contract
from typed_gate.spot.schemas import CurrencyPair
from tribulnation.sdk.core import SharedReads, Subscription
from tribulnation.sdk.market import Book

from tribulnation.gate.core import Mixin, wrap_exceptions

LISTING_TTL = timedelta(hours=1)
"""How long the lists of markets are reused."""
CONTRACTS = 'contracts'
"""`SharedReads` key of the list of contracts, which also has their prices and funding."""


@dataclass
class Cache:
  """Account key, reads and streams shared by everything built over one client."""

  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting the venue ID instead."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between markets and concurrent callers."""
  books: dict[tuple[Literal['spot', 'perp'], str], Subscription[Book]] = field(
    default_factory=dict[tuple[Literal['spot', 'perp'], str], Subscription[Book]]
  )
  """One upstream book per market, by exchange and ID."""


@dataclass(frozen=True, kw_only=True)
class VenueMixin(Mixin):
  """The lists of markets, shared over one client."""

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

    return await self.cache.reads.read(CONTRACTS, fetch, ttl=ttl)
