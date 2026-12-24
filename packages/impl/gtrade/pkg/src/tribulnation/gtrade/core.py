"""gTrade client ownership, venue constants and the reads markets share."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from functools import cached_property

from typing_extensions import (
  AsyncContextManager,
  AsyncIterable,
  Awaitable,
  Callable,
  Iterable,
  Literal,
  Mapping,
  Sequence,
  TypeVar,
)
from typed_gtrade import GTrade
from typed_gtrade.backend.schemas import BackendCollateral, BackendTradingVariables
from typed_gtrade.backend.streams.new_trade_history import BackendTradeHistoryFrame
from typed_gtrade.trading.schemas import Market, Position, Price, TraderAccount
from tribulnation.sdk import SDK
from tribulnation.sdk.core import (
  ApiError,
  AuthError,
  ManagedResource,
  NetworkError,
  SharedReads,
  Subscription,
  exception_wrapper,
)

from .sender import Sender

T = TypeVar('T')
VenueId = Literal['gtrade']
"""gTrade's venue ID."""

CHAIN_ID = 42161
"""Arbitrum, the chain served."""
EXCHANGE_ID = 'arbitrum-usdc'
"""The one exchange: gTrade on Arbitrum, margined in USDC."""
COLLATERAL = 'USDC'
"""The collateral: margin, P&L and fees settle in it."""
COLLATERAL_INDEX = 3
"""The number the venue gives USDC on Arbitrum."""
MAX_FEE_PER_GAS = 1_000_000_000
"""The default cap on the gas price a transaction pays, in wei (1 gwei)."""
PUBLIC_NODE = 'https://arb1.arbitrum.io/rpc'
"""Arbitrum's own node, for reads when no other is given."""
TIMEOUT = 30.0
"""Seconds a request may take."""
MARKETS_TTL = timedelta(minutes=1)
"""How old the market list may be: leverage limits, and with them whether a market
trades, change during the day."""

wrap_exceptions = exception_wrapper()
"""Decorate a function so gTrade client failures surface as SDK exceptions."""


def usdc_of(rows: Iterable[BackendCollateral]) -> BackendCollateral:
  """USDC's row among the collaterals.

  Raises:
    ApiError: The venue answered without USDC.
  """
  for row in rows:
    if row['collateralIndex'] == COLLATERAL_INDEX:
      return row
  raise ApiError('gTrade answered without the USDC collateral')


@dataclass(frozen=True, kw_only=True)
class Shared(SDK):
  """Own one client for one trader, and what its markets share."""

  client: GTrade = field(repr=False)
  address: str | None = None
  """The trader's address, not the agent's."""
  max_fee_per_gas: int = MAX_FEE_PER_GAS
  """The cap on the gas price a transaction pays, in wei."""
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `venue_id` instead."""
  reads: SharedReads = field(default_factory=SharedReads)
  """Reads shared between markets and concurrent callers."""
  leverages: dict[str, Decimal] = field(default_factory=dict[str, Decimal])
  """The leverage `set_leverage` last set on each market, by symbol."""
  max_order_usd: Decimal | None = None
  """The largest order that may open a position, in USD."""
  max_leverage: Decimal | None = None
  """The highest leverage an order may open at."""
  pairs: dict[str, Market] = field(default_factory=dict[str, Market])
  """The market list as last read: a position can be closed while the API is down."""

  @classmethod
  def new(
    cls,
    *,
    address: str | None = None,
    agent_private_key: str | None = None,
    api_key: str | None = None,
    rpc_url: str | None = None,
    max_fee_per_gas: int = MAX_FEE_PER_GAS,
    max_order_usd: Decimal | None = None,
    max_leverage: Decimal | None = None,
    validate: bool = True,
    account_id: str | None = None,
  ):
    """Build a client for one trader; the environment is never read.

    Args:
      address: The trader's address.
      agent_private_key: The key of an agent the trader delegated to.
      api_key: A read-only API key.
      rpc_url: URL of an Arbitrum node, which orders are read and sent through. By
        default, Arbitrum's public one.
      max_fee_per_gas: The cap on the gas price a transaction pays, in wei.
      max_order_usd: The largest order that may open a position, in USD.
      max_leverage: The highest leverage an order may open at.
      validate: Validate responses.
      account_id: Root SDK account key, the first segment of every market ID;
        defaults to the venue ID.
    """
    client = GTrade.new(
      agent=agent_private_key,
      api_key=api_key,
      rpc_url=rpc_url or PUBLIC_NODE,
      public=agent_private_key is None and api_key is None,
      validate=validate,
      timeout=TIMEOUT,
    )
    return cls(
      client=client,
      address=address,
      max_fee_per_gas=max_fee_per_gas,
      max_order_usd=max_order_usd,
      max_leverage=max_leverage,
      account_id=account_id,
    )

  @property
  def venue_id(self) -> VenueId:
    """The venue ID."""
    return 'gtrade'

  @cached_property
  def sender(self) -> Sender:
    """The one sender of the agent's transactions."""
    return Sender(client=self.client, max_fee_per_gas=self.max_fee_per_gas)

  @cached_property
  def client_resource(self) -> ManagedResource[object]:
    """Own the client with the SDK's exception translation on entry and exit."""
    return ManagedResource(
      resource=self.client, wrap_enter=wrap_exceptions, wrap_exit=wrap_exceptions
    )

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """The client owns every connection."""
    yield self.client_resource

  @SDK.method
  @wrap_exceptions
  async def call(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Translate one request, or one page: the unit SDK retries apply to."""
    return await fn()

  def require_address(self) -> str:
    """The trader's address, for a public read of the account.

    Raises:
      AuthError: No address is configured.
    """
    if self.address is None:
      raise AuthError('gTrade account reads need the trader `address`')
    return self.address

  def require_account(self) -> str:
    """The trader's address, once the client can read the account.

    Raises:
      AuthError: No address, or neither an API key nor an agent key, is configured.
    """
    if self.client.credentials is None:
      raise AuthError('gTrade account reads need an `api_key` or `agent_private_key`')
    return self.require_address()

  def require_agent(self):
    """Check that the client can sign for the account.

    Raises:
      AuthError: No address or no agent key is configured.
    """
    credentials = self.client.credentials
    if credentials is None or credentials.agent is None:
      raise AuthError(
        'gTrade orders need an `agent_private_key`: an API key only reads'
      )
    self.require_address()

  @cached_property
  def trade_events(self) -> Subscription[BackendTradeHistoryFrame]:
    """The trader's history events on every market: the client takes one subscription to
    them at a time, so markets share it."""

    @wrap_exceptions
    async def connect() -> tuple[
      AsyncIterable[BackendTradeHistoryFrame], Callable[[], Awaitable[object]]
    ]:
      """Subscribe to every trader's events."""
      address = self.require_address().lower()
      stack = AsyncExitStack()
      stream = await stack.enter_async_context(
        self.client.backend.streams.new_trade_history()
      )

      @wrap_exceptions
      async def own() -> AsyncIterator[BackendTradeHistoryFrame]:
        """The trader's among them."""
        async for event in stream:
          if event['address'].lower() == address:
            yield event

      return own(), wrap_exceptions(stack.aclose)

    return Subscription[BackendTradeHistoryFrame].of(connect)

  @cached_property
  def price_updates(self) -> Subscription[Mapping[str, Price]]:
    """Every market's prices by symbol, whenever some change: the client takes one
    subscription to them at a time, so markets share it."""

    @wrap_exceptions
    async def connect() -> tuple[
      AsyncIterable[Mapping[str, Price]], Callable[[], Awaitable[object]]
    ]:
      """Subscribe to every market's prices."""
      stack = AsyncExitStack()
      stream = await stack.enter_async_context(self.client.trading.streams.prices())

      @wrap_exceptions
      async def prices() -> AsyncIterator[Mapping[str, Price]]:
        """All the prices after each frame, which has only the ones that changed."""
        current: Mapping[str, Price] = {}
        seq: int | None = None
        async for frame in stream:
          if seq is not None and frame['seq'] != seq + 1:
            raise NetworkError(f'gTrade prices skipped: {seq} -> {frame["seq"]}')
          seq = frame['seq']
          changed = {price['market']: price for price in frame['data']}
          current = changed if frame['snapshot'] else {**current, **changed}
          yield current

      return prices(), wrap_exceptions(stack.aclose)

    return Subscription[Mapping[str, Price]].of(connect)

  async def markets(self, *, refetch: bool = False) -> Mapping[str, Market]:
    """Every market quoted in USD, delisted ones included, by symbol (`BTC/USD`)."""

    async def fetch() -> dict[str, Market]:
      """Read the market list."""
      rows = await self.call(self.client.trading.markets.list)
      found = {row['symbol']: row for row in rows if row['quote'] == 'USD'}
      self.pairs.update(found)
      return found

    return await self.reads.read('markets', fetch, ttl=None if refetch else MARKETS_TTL)

  async def market(self, symbol: str, *, refetch: bool = False) -> Market:
    """One market by symbol, delisted ones included: their positions can be closed.

    Raises:
      ValueError: gTrade has no such market, or does not quote it in USD.
    """
    row = (await self.markets(refetch=refetch)).get(symbol)
    if row is None:
      raise ValueError(f'gTrade has no market {symbol!r} quoted in USD')
    return row

  async def prices(self, *, ttl: timedelta | None) -> Mapping[str, Price]:
    """The mark and index prices by symbol; a market without a price is absent."""

    async def fetch() -> dict[str, Price]:
      """Read every price."""
      rows = await self.call(self.client.trading.markets.prices)
      return {row['market']: row for row in rows}

    return await self.reads.read('prices', fetch, ttl=ttl)

  async def account(self, *, ttl: timedelta | None) -> TraderAccount:
    """The trader's balances, allowances and fee tier."""
    address = self.require_account()
    return await self.reads.read(
      'account',
      lambda: self.call(lambda: self.client.trading.account.get(address)),
      ttl=ttl,
    )

  async def positions(self, *, ttl: timedelta | None) -> Sequence[Position]:
    """The trader's open trades, on every market and collateral."""
    address = self.require_account()
    return await self.reads.read(
      'positions',
      lambda: self.call(lambda: self.client.trading.account.positions(address)),
      ttl=ttl,
    )

  async def collateral(self, *, ttl: timedelta | None) -> BackendCollateral:
    """USDC's fee flags and open interest; its lists are indexed by `pairIndex`.

    Raises:
      ApiError: The venue answered without USDC.
    """

    async def fetch() -> BackendCollateral:
      """Read every collateral and keep USDC's."""
      variables = await self.call(
        lambda: self.client.backend.trading_variables.by_keys(['collaterals'])
      )
      return usdc_of(variables.get('collaterals', []))

    return await self.reads.read('collateral', fetch, ttl=ttl)

  async def variables(self, *, ttl: timedelta | None) -> BackendTradingVariables:
    """Every parameter of the venue's contracts; its lists are indexed by `pairIndex`."""
    return await self.reads.read(
      'variables',
      lambda: self.call(self.client.backend.trading_variables.get),
      ttl=ttl,
    )
