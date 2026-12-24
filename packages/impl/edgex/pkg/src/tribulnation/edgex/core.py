"""edgeX client ownership, request middleware, cached contracts and shared reads."""

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property

from typing_extensions import (
  AsyncContextManager,
  Awaitable,
  Callable,
  Iterable,
  Literal,
  Mapping,
  TypedDict,
  TypeVar,
)
from typed_edgex import EdgeX
from typed_edgex.account.asset import AccountAsset
from typed_edgex.meta.metadata import Contract
from typed_edgex.quote.ticker import ContractTicker
from tribulnation.sdk import SDK
from tribulnation.sdk.core import (
  ApiError,
  ManagedResource,
  SharedReads,
  Subscription,
  exception_wrapper,
)
from tribulnation.sdk.market import Book, ExchangeTrade

T = TypeVar('T')

COLLATERAL = 'USDC'
"""The one collateral asset: every contract is quoted, margined and charged in it."""
COLLATERAL_ID = '1000'
"""`COLLATERAL`'s coin id, the only name account rows give it."""

BookLevel = Literal[15, 200]
"""The depths edgeX serves books at, in price levels per side."""


class Settings(TypedDict, total=False):
  """edgeX order settings, under `settings['edgex']`."""

  reduce_only: bool
  """Only reduce the position. At low liquidity, or at the open-interest cap, edgeX
  accepts no other order."""


@dataclass(frozen=True, kw_only=True)
class Shared(SDK):
  """Own one client for one edgeX account; cache contracts and share reads and streams."""

  client: EdgeX
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `edgex` instead."""
  contracts: dict[str, Contract] = field(default_factory=dict[str, Contract])
  """Every contract, hidden ones included, by name."""
  names: dict[str, str] = field(default_factory=dict[str, str])
  """Every contract's name by contract id, loaded with `contracts`."""
  lock: asyncio.Lock = field(default_factory=asyncio.Lock)
  """Held while loading `contracts` and `names`."""
  books: dict[tuple[str, BookLevel], Subscription[Book]] = field(
    default_factory=dict[tuple[str, BookLevel], Subscription[Book]]
  )
  """One shared upstream book per contract id and level."""
  fills: dict[str, Subscription[ExchangeTrade]] = field(
    default_factory=dict[str, Subscription[ExchangeTrade]]
  )
  """The account's one shared upstream of fills, once opened."""
  sent_ids: dict[str, int] = field(default_factory=dict[str, int])
  """How many calls sent each client id the caller gave, oldest first: an order may rest
  under each, so another call's refusal proves nothing about it."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between markets and concurrent callers."""
  ticker_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
  """Held while subscribed to the ticker channel, which a connection opens only once."""

  @classmethod
  def new(
    cls,
    *,
    trading_account_id: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    passphrase: str | None = None,
    signer_private_key: str | None = None,
    public: bool = False,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a client for one edgeX account; see `EdgexMarket.new`."""
    return cls(
      account_id=account_id,
      client=EdgeX.new(
        account_id=trading_account_id,
        api_key=api_key,
        api_secret=api_secret,
        passphrase=passphrase,
        signer_private_key=signer_private_key,
        public=public,
        validate=validate,
      ),
    )

  @cached_property
  def client_resource(self) -> ManagedResource[object]:
    """Own the client with the SDK's exception translation on entry and exit."""
    return ManagedResource(
      resource=self.client,
      wrap_enter=exception_wrapper(),
      wrap_exit=exception_wrapper(),
    )

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """The client root owns every transport."""
    yield self.client_resource

  @SDK.method
  @exception_wrapper()
  async def call(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Translate and retry one request."""
    return await fn()

  @exception_wrapper()
  def require_signer(self):
    """Check the client can sign orders, before building one.

    Raises:
      AuthError: It is public, or has no signer key.
    """
    self.client.http.require_credentials().require_signer()

  async def load_contracts(self, *, refetch: bool = False) -> Mapping[str, Contract]:
    """Every contract by name, from one request, cached until `refetch`."""
    async with self.lock:
      if refetch or not self.contracts:
        metadata = await self.call(self.client.meta.metadata)
        self.contracts.clear()
        self.contracts.update((c['contractName'], c) for c in metadata['contractList'])
        self.names.clear()
        self.names.update((c['contractId'], n) for n, c in self.contracts.items())
    return self.contracts

  async def contract(self, name: str, *, refetch: bool = False) -> Contract:
    """One contract's cached row.

    Raises:
      ValueError: edgeX has no contract of that name.
    """
    contracts = await self.load_contracts(refetch=refetch)
    if name not in contracts:
      raise ValueError(f'Unknown edgeX contract: {name!r}')
    return contracts[name]

  async def name_of(self, contract_id: str) -> str:
    """The name of the contract an account row is about, refetching the contracts once
    for one that is not cached.

    Raises:
      ApiError: edgeX does not list the contract.
    """
    await self.load_contracts()
    if contract_id not in self.names:
      await self.load_contracts(refetch=True)
    if contract_id not in self.names:
      raise ApiError(f'edgeX does not list contract {contract_id}')
    return self.names[contract_id]

  async def asset(self, *, ttl: timedelta | None) -> AccountAsset:
    """The account's settings, positions and collateral, from one request shared for
    `ttl`."""
    return await self.reads.read(
      ('asset',), lambda: self.call(self.client.account.asset), ttl=ttl
    )

  async def rest_tickers(
    self, *, ttl: timedelta | None
  ) -> Mapping[str, ContractTicker]:
    """Every contract's REST ticker by contract id, from one request shared for `ttl`."""

    async def fetch() -> Mapping[str, ContractTicker]:
      """Read every ticker."""
      rows = await self.call(self.client.quote.ticker)
      return {row['contractId']: row for row in rows}

    return await self.reads.read(('tickers',), fetch, ttl=ttl)
