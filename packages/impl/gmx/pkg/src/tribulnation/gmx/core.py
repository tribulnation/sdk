"""GMX client ownership, and the reads its markets share."""

import asyncio
import logging
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import cached_property

from typing_extensions import (
  AsyncContextManager,
  AsyncIterable,
  Awaitable,
  Callable,
  Iterable,
  Mapping,
  Sequence,
  TypeVar,
)
from eth_utils.address import is_checksum_address
from typed_gmx import GMX
from typed_gmx.api.markets.list import Market
from typed_gmx.api.markets.tickers import MarketTicker
from typed_gmx.api.orders.txns.submit import SignedOrder
from typed_gmx.core.transactions import SignedTransaction
from typed_gmx.contracts.reader.get_account_orders import AccountOrder
from typed_gmx.schemas import ContractPosition, PriceRange, Trade
from typed_gmx.streams.book import BookFrame
from tribulnation.sdk import SDK
from tribulnation.sdk.core import (
  AuthError,
  Error,
  ManagedResource,
  MissingData,
  SharedReads,
  Subscription,
  exception_wrapper,
)

from .network import NETWORKS, Listing, Network, Pool, VenueId
from .polling import new_trades
from .pools import listings_of, read_pools
from .sent import Seen, Sent

log = logging.getLogger(__name__)

T = TypeVar('T')

MAX_ORDER_FEE = Decimal(2)
"""The default for the most USDC an order may pay to be sent and executed."""
EVERY = 1000
"""How many positions or orders to ask a contract for: more than an account can have."""
MARKETS_TTL = timedelta(minutes=1)
"""How old the market list may be: leverage limits and fees change with the session of
stocks and commodities."""

POOLS_TTL = timedelta(days=1)
"""How old the pools read from the chain may be: only new ones are missing then."""

EVENTS_PAGE = 300
"""Order events per page, GMX's maximum."""

wrap_exceptions = exception_wrapper()
"""Decorate a function so GMX client failures surface as SDK exceptions."""


@dataclass(frozen=True, kw_only=True)
class Shared(SDK):
  """Own one client for one wallet, and what its markets share."""

  client: GMX = field(repr=False)
  venue_id: VenueId
  address: str | None = None
  """The wallet; `None` for market data alone."""
  max_order_fee: Decimal = MAX_ORDER_FEE
  """The most USDC an order may pay to be sent and executed."""
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `venue_id` instead."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between markets and concurrent callers."""
  books: dict[str, Subscription[BookFrame]] = field(
    default_factory=dict[str, Subscription[BookFrame]]
  )
  """Each market's book, by address: the client takes one subscription to it at a time."""
  leverages: dict[str, Decimal] = field(default_factory=dict[str, Decimal])
  """The leverage `set_leverage` last set on each market, by address."""
  sent: dict[str, Sent] = field(default_factory=dict[str, Sent])
  """The orders this client signed or found again, by client order ID."""
  locks: defaultdict[str, asyncio.Lock] = field(
    default_factory=lambda: defaultdict[str, asyncio.Lock](asyncio.Lock)
  )
  """One order at a time is placed on each market, by address."""
  sending: asyncio.Lock = field(default_factory=asyncio.Lock)
  """One transaction of the wallet at a time is numbered and sent through the node."""
  seen: Seen = field(default_factory=Seen)
  """The last of the wallet's own transactions that this client saw mined."""
  started: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
  """An order sent by an earlier client is older."""
  closed: asyncio.Event = field(default_factory=asyncio.Event)
  """Set once the owner has left: a dropped book is not reopened then."""

  @classmethod
  def new(
    cls,
    *,
    venue: VenueId = 'gmx',
    private_key: str | None = None,
    address: str | None = None,
    rpc_url: str | None = None,
    max_order_fee: Decimal = MAX_ORDER_FEE,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a client for one chain, from the arguments of `GMXMarket.new`.

    Raises:
      ValueError: `address` is not that of `private_key`.
    """
    network = NETWORKS[venue]
    client = GMX.new(
      private_key,
      public=private_key is None,
      chain=network.chain,
      rpc_url=rpc_url or network.rpc_url,
      validate=validate,
    )
    if client.account is not None:
      if address is not None and address.lower() != client.address.lower():
        raise ValueError(f'The GMX private key is of {client.address}, not {address}')
      address = client.address
    return cls(
      client=client,
      venue_id=venue,
      address=address,
      max_order_fee=max_order_fee,
      account_id=account_id,
    )

  @property
  def network(self) -> Network:
    """The venue's chain."""
    return NETWORKS[self.venue_id]

  @cached_property
  def client_resource(self) -> ManagedResource[object]:
    """Own the client with the SDK's exception translation on entry and exit."""
    return ManagedResource(
      resource=self.client, wrap_enter=wrap_exceptions, wrap_exit=wrap_exceptions
    )

  @asynccontextmanager
  async def open(self) -> AsyncIterator[None]:
    """Let books reopen until the owner leaves."""
    self.closed.clear()
    try:
      yield
    finally:
      self.closed.set()

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """The client owns every connection. Books stop reopening before it closes."""
    yield self.client_resource
    yield ManagedResource(
      resource=self.open(), wrap_enter=wrap_exceptions, wrap_exit=wrap_exceptions
    )

  @SDK.method
  @wrap_exceptions
  async def call(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Translate one request, or one page: the unit SDK retries apply to."""
    return await fn()

  @wrap_exceptions
  async def submit(self, order: SignedOrder):
    """Send a signed order once. Not through `call`: after a retry, a refusal would not
    tell whether the first attempt arrived."""
    await self.client.api.orders.txns.submit(order)

  @wrap_exceptions
  async def send(self, transaction: SignedTransaction):
    """Send a signed transaction through the node once. The same can be sent again."""
    await self.client.transactions.send_signed(transaction)

  def require_address(self) -> str:
    """The wallet, to read it.

    Raises:
      AuthError: Neither an address nor a key is configured.
    """
    if self.address is None:
      raise AuthError('GMX account reads need the wallet `address`')
    return self.address

  def require_key(self) -> str:
    """The wallet, once the client can sign for it.

    Raises:
      AuthError: No key is configured.
    """
    if self.client.account is None:
      raise AuthError('GMX orders need the wallet `private_key`')
    return self.client.address

  def market_id(self, market_token: str) -> str:
    """The market ID of a market token's address."""
    return f'{self.network.exchange_id}:{market_token}'

  def missing(self, market_token: str, *, field: str) -> MissingData:
    """The error for a `field` GMX does not have now for a market."""
    id = self.market_id(market_token)
    return MissingData(
      f'GMX has no current {field} for {id}', market_id=id, field=field
    )

  def market_token_of(self, market_id: str) -> str:
    """The market token's address in a market ID.

    Raises:
      ValueError: The ID is not of this venue's exchange, or has no checksummed address.
    """
    exchange, _, market_token = market_id.partition(':')
    if exchange != self.network.exchange_id or not is_checksum_address(market_token):
      raise ValueError(
        f'GMX market ids are {self.market_id("0x…")}, with the checksummed address of the '
        f"pool's market token, not GMX's name of the market: {market_id!r}"
      )
    return market_token

  async def rows(self, *, ttl: timedelta | None) -> Sequence[Market]:
    """Every pool as GMX lists it, swap-only ones included."""
    api = self.client.api
    return await self.reads.read('rows', lambda: self.call(api.markets.list), ttl=ttl)

  async def markets(self, *, refetch: bool = False) -> Mapping[str, Listing]:
    """Every perpetual of the exchange by address, those that take no orders included."""

    async def fetch() -> dict[str, Listing]:
      """Read the markets, their settings and the tokens they follow."""
      api = self.client.api
      rows, configs, tokens = await asyncio.gather(
        self.rows(ttl=None),
        self.call(api.markets.config),
        self.call(api.tokens.list),
      )
      return listings_of(self.network, rows, configs, tokens)

    return await self.reads.read('markets', fetch, ttl=None if refetch else MARKETS_TTL)

  async def market(self, market_token: str, *, refetch: bool = False) -> Listing:
    """One market by address, also when it takes no orders.

    Raises:
      ValueError: The exchange has no such market.
    """
    listing = (await self.markets(refetch=refetch)).get(market_token)
    if listing is None:
      raise ValueError(f'GMX has no market {self.market_id(market_token)!r}')
    return listing

  async def chain_pool(self, market_token: str) -> Pool:
    """One market by address, without GMX's API: from the chain, with the decimals of
    GMX's oracle, which is another server. Markets that GMX delisted are there too.

    Raises:
      ValueError: The exchange has no such market.
    """

    async def fetch() -> dict[str, Pool]:
      """Read them in one go."""
      return await self.call(lambda: read_pools(self.client, self.network))

    pool = (await self.reads.read('chain_pools', fetch, ttl=POOLS_TTL)).get(
      market_token
    )
    if pool is None:  # It may be new.
      pool = (await self.reads.read('chain_pools', fetch, ttl=None)).get(market_token)
    if pool is None:
      raise ValueError(f'GMX has no market {self.market_id(market_token)!r}')
    return pool

  async def pool(self, market_token: str) -> Pool:
    """One market by address, from the chain when GMX's API does not answer.

    Raises:
      ValueError: The exchange has no such market.
    """
    try:
      return await self.market(market_token)
    except Error as error:
      log.warning("GMX's API did not list its markets, reading the chain: %s", error)
      return await self.chain_pool(market_token)

  async def pools(self) -> Mapping[str, tuple[str, str]]:
    """The long and short token of every pool, by the address in lower case."""
    return {
      row['marketTokenAddress'].lower(): (
        row['longTokenAddress'],
        row['shortTokenAddress'],
      )
      for row in await self.rows(ttl=MARKETS_TTL)
    }

  async def tickers(self, *, ttl: timedelta | None) -> Mapping[str, MarketTicker]:
    """Every market's prices, open interest, rates and capacity, by address."""

    async def fetch() -> dict[str, MarketTicker]:
      """Read them in one request."""
      rows = await self.call(self.client.api.markets.tickers)
      return {row['marketTokenAddress']: row for row in rows}

    return await self.reads.read('tickers', fetch, ttl=ttl)

  async def closed_markets(self, *, ttl: timedelta | None) -> frozenset[str]:
    """The addresses of the markets whose session is closed."""

    async def fetch() -> frozenset[str]:
      """Read every market's state."""
      state = await self.call(self.client.oracle.markets.state)
      return frozenset(
        row['marketToken'] for row in state['markets'] if row['status'] == 'closed'
      )

    return await self.reads.read('closed_markets', fetch, ttl=ttl)

  async def prices(self) -> Mapping[str, PriceRange]:
    """The oracle's bid and ask of every token now, by address, in the contracts' format."""
    rows = await self.call(self.client.oracle.tickers)
    return {
      row['tokenAddress']: {'min': row['minPrice'], 'max': row['maxPrice']}
      for row in rows
    }

  async def positions(self, *, ttl: timedelta | None) -> Sequence[ContractPosition]:
    """The wallet's positions on every market and collateral, from the chain."""
    address, reader = self.require_address(), self.client.contracts.reader
    return await self.reads.read(
      'positions',
      lambda: self.call(
        lambda: reader.get_account_positions(address, start=0, end=EVERY)
      ),
      ttl=ttl,
    )

  async def orders(self) -> Sequence[AccountOrder]:
    """The wallet's orders that wait or rest now, on every market, from the chain."""
    address, reader = self.require_address(), self.client.contracts.reader
    return await self.call(
      lambda: reader.get_account_orders(address, start=0, end=EVERY)
    )

  async def balances(self, *, ttl: timedelta | None) -> Mapping[str, int]:
    """What the wallet holds of each token GMX uses, by address, in smallest units."""
    address = self.require_address()

    async def fetch() -> dict[str, int]:
      """Read them in one request."""
      rows = await self.call(lambda: self.client.api.wallet_balances(address))
      return {row['address']: row['balance'] for row in rows}

    return await self.reads.read('balances', fetch, ttl=ttl)

  async def allowance(self, *, ttl: timedelta | None) -> int:
    """How much of the wallet's USDC GMX may take, in smallest units."""
    address = self.require_address()

    async def fetch() -> dict[str, int]:
      """Read every token's in one request."""
      rows = await self.call(
        lambda: self.client.api.allowances(address, spender='router')
      )
      return {row['address']: row['allowance'] for row in rows}

    allowances = await self.reads.read('allowances', fetch, ttl=ttl)
    return allowances[self.network.collateral_address]

  def executions(
    self, *, market_address: str | None = None, since: datetime, until: datetime
  ) -> AsyncIterable[Sequence[Trade]]:
    """The wallet's executed orders from `since` to `until`, in pages, newest first."""
    return self.client.api.trades.list_paged(
      address=self.require_address(),
      market_address=market_address,
      since=since,
      until=until,
      actions=['OrderExecuted'],
      limit=EVENTS_PAGE,
    ).via(self.call)

  @cached_property
  def new_executions(self) -> Subscription[Trade]:
    """The wallet's executed orders on every market from now on."""

    async def read(since: datetime) -> Sequence[Trade]:
      """Those executed since a time, oldest first."""
      until = datetime.now(timezone.utc) + timedelta(minutes=5)
      pages = self.executions(since=since, until=until)
      return [row async for page in pages for row in page][::-1]

    return new_trades(read)

  def forget_account(self):
    """Drop the shared account reads: an order changed what they answer."""
    for key in ('positions', 'balances', 'allowances'):
      self.reads.forget(key)
