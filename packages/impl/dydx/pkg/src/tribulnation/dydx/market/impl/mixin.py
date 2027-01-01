from functools import cached_property
from typing_extensions import (
  TYPE_CHECKING,
  Annotated,
  AsyncContextManager,
  AsyncIterator,
  Literal,
  Iterable,
  TypedDict,
  Callable,
  Awaitable,
  TypeVar,
)
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
import asyncio
import pydantic
from pydantic import AwareDatetime

from typed_dydx.indexer.schemas import (
  PerpetualMarket,
  PerpetualPosition,
  Subaccount,
)
from typed_dydx import Dydx
from typed_dydx.chain import Chain
from typed_dydx.chain.comet.core import CometClient
from typed_dydx.indexer import Indexer
from typed_dydx.indexer.core import IndexerOptions
from typed_dydx.node.constants import DYDX_TESTNET_CHAIN_ID, DYDX_TESTNET_USDC_DENOM
from typed_core.grpc import GrpcClient
from typed_dydx.indexer.schemas import (
  SubaccountsNotification as ParentSubaccountNotification,
)
from typed_dydx.node.orders.types import Flags, TimeInForce
from typed_dydx.protos.dydxprotocol import clob as clob_proto
from typed_dydx.protos.dydxprotocol import feetiers as feetiers_proto
from tribulnation.sdk.core import (
  ManagedResource,
  SDK,
  SharedReads,
  Subscription,
  OverflowPolicy,
  AuthError,
  NetworkError,
)
from tribulnation.dydx.core import wrap_exceptions
from .depth import depth_stream
from .reconnect import Dropped, Reconnected
from .rules import parse_rules
from .fees import combined_fees, market_charge, market_discount_params, PPM
from tribulnation.sdk.market import Book, Fees, Rules

if TYPE_CHECKING:
  from .dedup import FillRace
  from .node_fills import NodeFill
  from .socket_fills import SocketItem

T = TypeVar('T')

CHAIN_TIMEOUT = 10.0
"""Seconds the chain may take to answer with a subaccount's leverage settings. The gRPC
client sets no limit of its own."""

TradesSource = Literal['indexer', 'node', 'socket', 'fastest']

INDEXER_RECONNECT_WINDOW = 3.0
"""Default `Settings.indexer_reconnect_window`, in seconds: an indexer reconnection
usually takes about 1.5 s."""

ParentFeedItem = ParentSubaccountNotification | Dropped | Reconnected
"""An item of the shared parent subaccounts feed (`parent_subaccounts_feed`)."""
"""Where `trades_stream` reads fills from. See `Settings.trades_source`."""


@pydantic.with_config({'extra': 'forbid'})
class Settings(TypedDict, total=False):
  tickers_fetch_depth: bool
  """Whether bulk tickers fetch order books for best bid and ask. Defaults to True."""
  tickers_depth_concurrent: int
  """Maximum concurrent order-book requests used to enrich bulk tickers. Defaults to 20."""
  flags: Flags
  """Order flags. Defaults to SHORT_TERM for market orders and LONG_TERM for limit/post_only orders.
  A market order takes only SHORT_TERM (`ValueError` otherwise)."""
  tif: TimeInForce
  """Time in force. Defaults to IOC for market orders, POST_ONLY for post_only orders and
  GOOD_TIL_TIME for limit orders. A market order takes only IOC (`ValueError` otherwise;
  the protocol has deprecated FILL_OR_KILL)."""
  short_term_gtb: int
  """GTB delta for short-term orders. The GTB will be `current_block() + short_term_gtb`"""
  long_term_gtbt: int
  """GTBT delta for long-term orders. The GTBT will be `current_block().time.seconds + long_term_gtbt`"""
  good_til_block: int
  """Absolute GTB for short-term orders, sent as is without reading the chain tip.

  The chain accepts heights from the next block up to its short-term window past the
  tip. Exclusive with `short_term_gtb`; only valid for `SHORT_TERM` orders."""
  good_til_block_time: AwareDatetime
  """Absolute GTBT for long-term and conditional orders, sent as is (whole seconds)
  without reading the chain tip. Exclusive with `long_term_gtbt`; not valid for
  `SHORT_TERM` orders."""
  reduce_only: bool
  trades_source: TradesSource
  """Where `trades_stream` reads fills from. Defaults to the account's `fill_source`,
  else `'indexer'`.

  - `'indexer'`: the indexer's `v4_parent_subaccounts` WebSocket channel. A dropped
    connection ends the stream with `NetworkError`; the fills of the gap are not read.
  - `'node'`: the account's full node (`full_node_grpc`/`full_node_rpc` on
    `accounts.Dydx`) only, about 0.4 s ahead of the indexer: its gRPC
    `StreamOrderbookUpdates` stream, finalized updates only. Fills of our orders and
    fills liquidating us come from the stream; deleveraging fills also read the block's
    `match` events (`block_results`) for side and price. `time` is `None`
    (the stream has no block time; `details['height']` has the block), `id` is synthetic
    (`<height>:<order id or subaccount:kind:perpetual>:<n>`) and `fee` is `None`. There
    is no fallback: fills finalized while the node is unreachable are missed, so the
    caller's reconciliation (e.g. `trades_history`) must cover them. The stream fails
    with `NetworkError` when the node is catching up or its latest block is old as it
    connects, since it would stream old blocks as new fills.
  - `'socket'`: a local fill daemon's unix socket (`fill_socket` on `accounts.Dydx`)
    only.
    Fills are built like node fills (synthetic `id`, `time` `None`, `fee` `None`) with
    `details['source'] == 'socket'`, `details['level']` (`'committed'` or `'proposed'`,
    the daemon's setting) and `details['round']`. When a proposed fill's proposal does
    not commit, a reversing trade follows (opposite `qty`, `details['revert']`). The
    feed reconnects forever and replays what it missed (up to 300 blocks).
  - `'fastest'`: every configured source raced: the indexer, plus the node and the
    socket when the account configures them (at least one is required). Each fill is
    emitted once, by whichever source delivers it first (`details['source']`). Each
    later copy logs (INFO) which source was first and by how many milliseconds, once
    per market however many streams race it; the client's `fill_race` keeps the totals
    and logs them every 10 minutes. A node or socket source that fails is dropped with
    a warning and the stream goes on. The indexer is the floor: while its channel
    reconnects after a dropped connection the other sources race on, and the fills of
    the gap are then read from REST; an indexer down for over
    `indexer_reconnect_window` seconds ends the stream with `NetworkError`.
  """
  indexer_reconnect_window: Annotated[float, pydantic.Field(ge=0)]
  """Seconds a `'fastest'` stream races on while the indexer's channel reconnects
  before it fails with `NetworkError`. Defaults to 3 (`INDEXER_RECONNECT_WINDOW`); `0`
  fails at once. The channel gives up by itself after a minute (`GIVE_UP_AFTER`), so a
  longer window acts as a minute."""


settings_adapter = pydantic.TypeAdapter(Settings)


@dataclass(kw_only=True)
class Shared(SDK):
  client: Dydx
  parent_subaccount: int = 0
  address: str | None
  venue_id: Literal['dydx', 'dydx_testnet'] = 'dydx'
  """The network this client is connected to, as a venue ID."""
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `venue_id` instead."""
  perpetual_markets: dict[str, PerpetualMarket] | None = None
  fee_tier: feetiers_proto.PerpetualFeeTier | None = None
  standard_fee_tier: feetiers_proto.PerpetualFeeTier | None = None
  market_discounts: dict[int, feetiers_proto.PerMarketFeeDiscountParams] | None = None
  parent_subaccount_subscriptions: dict[int, Subscription[ParentFeedItem]] = field(
    default_factory=dict[int, Subscription[ParentFeedItem]]
  )
  depth_subscriptions: dict[str, Subscription[Book]] = field(
    default_factory=dict[str, Subscription[Book]]
  )
  full_node: Chain | None = None
  """Chain client of the account's own full node: its gRPC streams fills
  (`StreamOrderbookUpdates`) and its CometBFT RPC serves `block_results` for
  deleveraging fills. Separate from `client.chain`, the public endpoints."""
  node_subscription: 'Subscription[NodeFill] | None' = None
  """The full node fill feed, created by the first node-sourced `trades_stream`."""
  fill_source: TradesSource | None = None
  """The account's default `trades_source`; a per-call setting overrides it."""
  fill_socket: str | None = None
  """Path of a local fill daemon's unix socket, for the `'socket'` and `'fastest'`
  trades sources."""
  socket_subscription: 'Subscription[SocketItem] | None' = None
  """The socket fill feed, created by the first socket-sourced `trades_stream`."""
  fill_race: 'FillRace | None' = None
  """Which source delivered each fill first, across this client's `'fastest'` streams;
  created by the first one."""
  reads: SharedReads = field(default_factory=SharedReads)
  """The address's reads, shared between markets and concurrent callers."""

  def require_address(self) -> str:
    """Require an account only when an account-scoped operation uses it."""
    if self.address is None:
      raise AuthError('An address or mnemonic is required for account-scoped dYdX data')
    return self.address

  @wrap_exceptions
  async def load_markets(self, *, refetch: bool = False) -> dict[str, PerpetualMarket]:
    if refetch or self.perpetual_markets is None:
      self.perpetual_markets = (await self.client.indexer.data.get_markets())['markets']
    return self.perpetual_markets

  @wrap_exceptions
  async def live_markets(self, *, ttl: timedelta | None) -> dict[str, PerpetualMarket]:
    """Every market with its current oracle price and open interest, from one request
    shared for `ttl`, which also reloads the cached list."""
    return await self.reads.read(
      ('markets',), lambda: self.load_markets(refetch=True), ttl=ttl
    )

  @wrap_exceptions
  async def parent_positions(self, *, ttl: timedelta | None) -> list[PerpetualPosition]:
    """The positions of the parent subaccount and its children, from one request shared
    for `ttl`."""
    address = self.require_address()
    return await self.reads.read(
      ('positions',),
      lambda: self.client.indexer.data.list_parent_positions(
        address, parent_subaccount=self.parent_subaccount
      ),
      ttl=ttl,
    )

  @wrap_exceptions
  async def subaccount(self, number: int, *, ttl: timedelta | None) -> Subaccount:
    """One subaccount's equity and open positions, from one request shared for `ttl`."""
    address = self.require_address()
    response = await self.reads.read(
      ('subaccount', number),
      lambda: self.client.indexer.data.get_subaccount(
        address=address, subaccount=number
      ),
      ttl=ttl,
    )
    return response['subaccount']

  @wrap_exceptions
  async def load_fee_tier(
    self, *, refetch: bool = False
  ) -> feetiers_proto.PerpetualFeeTier:
    if refetch or self.fee_tier is None:
      response = await self.client.chain.feetiers.user_fee_tier(self.require_address())
      if response.tier is None:
        raise ValueError('dYdX fee tier response did not include a tier')
      self.fee_tier = response.tier
    return self.fee_tier

  async def rules(self, market: str, *, refetch: bool = False) -> Rules:
    """Read public metadata and the baseline schedule with active market holidays."""
    markets = await self.load_markets(refetch=refetch)
    fees = await self.fees(markets[market], personal=False, refetch=refetch)
    return parse_rules(markets[market], fees)

  @wrap_exceptions
  async def load_market_charge(
    self, clob_pair_id: int, *, refetch: bool = False
  ) -> int:
    """Load public holiday parameters and evaluate against the latest chain time."""
    if self.market_discounts is None or refetch:
      entries = await market_discount_params(self.client.chain.feetiers)
      discounts = {entry.clob_pair_id: entry for entry in entries}
      if len(discounts) != len(entries):
        raise ValueError('dYdX market fee discounts contain duplicate CLOB pair IDs')
      self.market_discounts = discounts
    discount = self.market_discounts.get(clob_pair_id)
    if discount is None:
      return PPM
    latest = await self.client.chain.tendermint.get_latest_block()
    block = latest.block
    if block is None or block.header is None or block.header.time is None:
      raise ValueError('Latest dYdX block response did not include a timestamp')
    return market_charge(discount, block.header.time)

  @wrap_exceptions
  async def fees(
    self,
    market: PerpetualMarket,
    *,
    personal: bool,
    refetch: bool = False,
  ) -> Fees:
    """Combine the public or referral-adjusted personal tier with all fee discounts."""
    tier, charge = await asyncio.gather(
      self.load_fee_tier(refetch=refetch)
      if personal
      else self.load_standard_fee_tier(refetch=refetch),
      self.load_market_charge(int(market['clobPairId']), refetch=refetch),
    )
    staking_discount = 0
    if personal:
      staking = await self.client.chain.feetiers.user_staking_tier(
        self.require_address()
      )
      if staking.fee_tier_name != tier.name:
        raise ValueError(
          'dYdX account fee tier changed during fee calculation; refetch'
        )
      staking_discount = staking.discount_ppm
    return combined_fees(tier, charge_ppm=charge, staking_discount_ppm=staking_discount)

  @wrap_exceptions
  async def load_standard_fee_tier(
    self, *, refetch: bool = False
  ) -> feetiers_proto.PerpetualFeeTier:
    """Select the public tier without volume/share qualifications."""
    if self.standard_fee_tier is None or refetch:
      response = await self.client.chain.feetiers.perpetual_fee_params()
      if response.params is None:
        raise ValueError('dYdX public fee parameters are missing')
      tiers = [
        tier
        for tier in response.params.tiers
        if tier.absolute_volume_requirement == 0
        and tier.total_volume_share_requirement_ppm == 0
        and tier.maker_volume_share_requirement_ppm == 0
      ]
      if len(tiers) != 1:
        raise ValueError('dYdX public fee parameters must identify one base tier')
      self.standard_fee_tier = tiers[0]
    return self.standard_fee_tier

  def parent_account_subscription(self, parent_subaccount: int):
    """The parent subaccount's channel, shared by its streams; it reconnects, signals
    the drop and the reconnection, and backfills the fills of a gap
    (`parent_subaccounts_feed`)."""
    from .parent_feed import parent_subaccounts_feed

    if parent_subaccount not in self.parent_subaccount_subscriptions:
      self.parent_subaccount_subscriptions[parent_subaccount] = Subscription.of(
        parent_subaccounts_feed(self, parent_subaccount)
      )
    return self.parent_subaccount_subscriptions[parent_subaccount]

  def depth_subscription(self, market: str):
    if market not in self.depth_subscriptions:
      self.depth_subscriptions[market] = Subscription.of(
        depth_stream(self.client.indexer, market)
      )
    return self.depth_subscriptions[market]

  @cached_property
  def client_resource(self) -> ManagedResource[object]:
    """Own client with the venue's entry and cleanup policies."""
    return ManagedResource(
      resource=self.client,
      wrap_enter=wrap_exceptions,
      wrap_exit=wrap_exceptions,
    )

  @cached_property
  def full_node_resource(self) -> ManagedResource[object] | None:
    """Own the full node's chain client, when configured."""
    if self.full_node is None:
      return None
    return ManagedResource(
      resource=self.full_node, wrap_enter=wrap_exceptions, wrap_exit=wrap_exceptions
    )

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    yield self.client_resource
    if self.full_node_resource is not None:
      yield self.full_node_resource


FULL_NODE_GRPC_PORT = 9090
"""Default gRPC port of a dYdX full node."""


def full_node_chain(*, grpc: str, rpc: str) -> Chain:
  """A chain client of one full node.

  Args:
    grpc: Plaintext gRPC `host:port`; the port defaults to 9090.
    rpc: CometBFT RPC URL.
  """
  host, sep, port = grpc.rpartition(':')
  if not sep or not port.isdigit():
    host, port = grpc, str(FULL_NODE_GRPC_PORT)
  return Chain.new(
    GrpcClient(host=host, port=int(port), ssl=False),
    chain_comet_client=CometClient(base_url=rpc.rstrip('/')),
  )


@dataclass(kw_only=True, frozen=True)
class ExchangeMixin(SDK):
  shared: Shared

  @SDK.method
  @wrap_exceptions
  async def call_dydx(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Retry individual translated requests through the caller's SDK context."""
    return await fn()

  async def leverage_settings(
    self, address: str, subaccount: int
  ) -> clob_proto.QueryLeverageResponse:
    """A subaccount's leverage settings on the chain.

    Without an answer within `CHAIN_TIMEOUT` the connection is closed, so the next chain
    query opens another: one that died silently would hang every later query too. Other
    chain queries in flight on it fail as a dropped connection. No order is sent over it.

    Raises:
      NetworkError: No answer within `CHAIN_TIMEOUT`.
    """
    chain = self.client.chain
    channel = chain.grpc_client.channel
    try:
      async with asyncio.timeout(CHAIN_TIMEOUT):
        return await chain.clob.leverage(address, number=subaccount)
    except TimeoutError as e:
      if chain.grpc_client.channel is channel:
        chain.grpc_client.close()
      raise NetworkError(f'No answer from the chain within {CHAIN_TIMEOUT:g} s') from e

  async def custom_imfs(
    self, subaccount: int, *, ttl: timedelta | None
  ) -> dict[int, int]:
    """A subaccount's own initial margin fractions, in ppm by CLOB pair, from one chain
    query shared for `ttl`."""
    address = self.address
    settings = await self.shared.reads.read(
      ('leverage', subaccount),
      lambda: self.call_dydx(lambda: self.leverage_settings(address, subaccount)),
      ttl=ttl,
    )
    return {e.clob_pair_id: e.custom_imf_ppm for e in settings.clob_pair_leverage}

  @classmethod
  def new(
    cls,
    *,
    mnemonic: str | None = None,
    private_key: str | None = None,
    public: bool = False,
    address: str | None = None,
    mainnet: bool = True,
    validate: bool = True,
    parent_subaccount: int = 0,
    account_id: str | None = None,
    full_node_grpc: str | None = None,
    full_node_rpc: str | None = None,
    fill_source: TradesSource | None = None,
    fill_socket: str | None = None,
    indexer_rest_url: str | None = None,
    indexer_ws_url: str | None = None,
    validator_grpc: str | None = None,
    validator_rpc: str | None = None,
  ):
    """Create a surface over a new client.

    Args:
      mnemonic: Account mnemonic.
      private_key: Account or API wallet private key.
      public: Allow credential-free usage for public data.
      address: Account address; derived from the wallet when omitted.
      mainnet: Use mainnet when true, testnet when false.
      validate: Validate indexer responses.
      parent_subaccount: Parent subaccount number.
      account_id: Root SDK account key, the first segment of every ID; defaults to
        the venue ID.
      full_node_grpc: `host:port` of a full node's gRPC streaming endpoint, for the
        `'node'` and `'fastest'` trades sources (with `full_node_rpc`).
      full_node_rpc: The same node's CometBFT RPC URL, read for deleveraging fills.
      fill_source: Default `trades_source` of `trades_stream` (see `Settings`).
      fill_socket: Path of a local fill daemon's unix socket, for the `'socket'` and
        `'fastest'` trades sources.
      indexer_rest_url: Indexer HTTP base URL (e.g. `https://indexer.dydx.trade/`);
        overrides `mainnet`'s.
      indexer_ws_url: Indexer WebSocket URL (e.g. `wss://indexer.dydx.trade/v4/ws`);
        overrides `mainnet`'s.
      validator_grpc: Plaintext gRPC `host:port` (port defaults to 9090) that chain
        queries and order broadcasts use, instead of the default provider. Requires
        `validator_rpc`.
      validator_rpc: The same node's CometBFT RPC URL. Requires `validator_grpc`.
    """
    indexer: IndexerOptions = {'validate': validate}
    if indexer_rest_url is not None:
      indexer['http_url'] = indexer_rest_url
    if indexer_ws_url is not None:
      indexer['ws_url'] = indexer_ws_url
    if (validator_grpc is None) != (validator_rpc is None):
      raise ValueError('Set both `validator_grpc` and `validator_rpc`, or neither.')
    if validator_grpc is not None and validator_rpc is not None:
      chain = full_node_chain(grpc=validator_grpc, rpc=validator_rpc)
      client = (
        Dydx.new(
          mnemonic,
          private_key=private_key,
          address=address,
          indexer=Indexer.mainnet(**indexer),
          chain=chain,
          public=public,
        )
        if mainnet
        else Dydx.new(
          mnemonic,
          private_key=private_key,
          address=address,
          indexer=Indexer.testnet(**indexer),
          chain=chain,
          public=public,
          chain_id=DYDX_TESTNET_CHAIN_ID,
          usdc_denom=DYDX_TESTNET_USDC_DENOM,
          mnemonic_env='DYDX_TESTNET_MNEMONIC',
          private_key_env='DYDX_TESTNET_PRIVATE_KEY',
        )
      )
    else:
      client = (
        Dydx.mainnet(
          mnemonic,
          private_key=private_key,
          address=address,
          indexer=indexer,
          public=public,
        )
        if mainnet
        else Dydx.testnet(
          mnemonic,
          private_key=private_key,
          address=address,
          indexer=indexer,
          public=public,
        )
      )
    if address is None and client.node.wallet is not None:
      address = client.node.require_wallet().address
    return cls(
      shared=Shared(
        client=client,
        address=address,
        parent_subaccount=parent_subaccount,
        venue_id='dydx' if mainnet else 'dydx_testnet',
        account_id=account_id,
        full_node=(
          full_node_chain(grpc=full_node_grpc, rpc=full_node_rpc)
          if full_node_grpc is not None and full_node_rpc is not None
          else None
        ),
        fill_source=fill_source,
        fill_socket=fill_socket,
      )
    )

  @property
  def venue_id(self) -> Literal['dydx', 'dydx_testnet']:
    """The venue this object trades on: `'dydx'` or `'dydx_testnet'`."""
    return self.shared.venue_id

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.shared.venue_id

  @property
  def client(self):
    return self.shared.client

  @property
  def indexer(self):
    return self.shared.client.indexer

  @property
  def address(self):
    return self.shared.require_address()

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    yield self.shared

  def subscribe_parent_subaccount(
    self,
    parent_subaccount: int,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
  ) -> AsyncContextManager[AsyncIterator[ParentSubaccountNotification]]:
    """The parent subaccount's notifications, ending with `NetworkError` when the
    connection drops, while the shared channel reconnects for `subscribe_parent_feed`."""
    return ended_by_drops(
      self.subscribe_parent_feed(
        parent_subaccount, queue_size=queue_size, overflow=overflow
      )
    )

  def subscribe_parent_feed(
    self,
    parent_subaccount: int,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
  ) -> AsyncContextManager[AsyncIterator[ParentFeedItem]]:
    """The parent subaccount's shared feed, across reconnections: `Dropped` and
    `Reconnected` mark a gap, whose fills follow as a `backfill` notification."""
    return self.shared.parent_account_subscription(parent_subaccount).subscribe(
      queue_size=queue_size, overflow=overflow
    )

  def subscribe_depth(
    self, market: str, *, queue_size: int = 1, overflow: OverflowPolicy = 'latest'
  ):
    return self.shared.depth_subscription(market).subscribe(
      queue_size=queue_size, overflow=overflow
    )


@asynccontextmanager
async def ended_by_drops(
  feed: AsyncContextManager[AsyncIterator[ParentFeedItem]],
):
  """`feed`'s notifications until its connection drops, which raises `NetworkError`.

  A backfill (of a gap this subscriber joined during) is skipped as well: it would
  only bring fills from before the subscription.
  """
  async with feed as items:

    async def notifications() -> AsyncIterator[ParentSubaccountNotification]:
      async for item in items:
        if isinstance(item, Dropped):
          raise NetworkError(*item.error.args) from item.error
        if isinstance(item, Reconnected) or item.get('backfill'):
          continue
        yield item

    yield notifications()


@dataclass(kw_only=True, frozen=True)
class MarketMixin(ExchangeMixin):
  perpetual_market: PerpetualMarket
  subaccount: int = 0

  @property
  def market(self) -> str:
    return self.perpetual_market['ticker']
