"""Gateway WebSocket proxy: Connection, ProxySDK/Market/Exchange/Venue."""

from typing_extensions import (
  Any,
  AsyncIterable,
  Awaitable,
  Collection,
  Mapping,
  Sequence,
  TypeVar,
)
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from datetime import datetime, timedelta
from pathlib import Path
import asyncio
import logging
from uuid import uuid4
from types import TracebackType

import aiohttp
import msgspec

from tribulnation.sdk.core import (
  managed_tasks,
  NetworkError,
  PaginatedResponse,
  StreamInbox,
  OverflowPolicy,
)
from tribulnation.sdk.market import (
  POSITION_LIMIT_TTL,
  TradingMarkets,
  Market,
  SpotMarket,
  MarginMarket,
  PerpMarket,
  is_spot,
  is_perp,
  QualifiedExchangeId,
  QualifiedMarketId,
)
from tribulnation.sdk.market.venue import TradingVenue, ExchangeDescription
from tribulnation.sdk.market.exchange import (
  Exchange,
  SpotExchange,
  MarginExchange,
  PerpExchange,
)
from tribulnation.sdk.impl.accounts import VenueId
from tribulnation.sdk.market import (
  Book,
  Depth,
  CancelAfter,
  Candle,
  CandleInterval,
  Fees,
  NextFunding,
  Ticker,
  PerpStats,
  Trade,
  Rules,
  SpotRules,
  Balance,
  SpotBalances,
  Settings,
  Order,
  OrderResponse,
  OrderState,
  Position,
  PerpPosition,
  RemainingPositionLimit,
  CashMargin,
  LeveragedMargin,
  PerpCollateral,
  FundingRate,
  FundingPayment,
  InterestPayment,
  VolumeQuota,
)

from . import codec
from .config import DEFAULT_SOCKET, gateway_configs

log = logging.getLogger(__name__)
T = TypeVar('T')


class GatewayError(Exception):
  """The gateway does not speak this client's protocol version."""

  def __init__(self, message: str, exc_type: str | None = None):
    """Initialize the gateway error."""
    super().__init__(message)
    self.exc_type = exc_type


@dataclass
class Connection:
  """Multiplexed WebSocket connection to the SDK gateway."""

  @dataclass(kw_only=True)
  class Context:
    """Hold the active transport and its pending consumers."""

    ws: aiohttp.ClientWebSocketResponse
    session: aiohttp.ClientSession
    recv_task: asyncio.Task[None]
    pending: dict[str, asyncio.Future[Any]] = field(
      default_factory=dict[str, asyncio.Future[Any]]
    )
    subs: dict[str, StreamInbox[Any]] = field(
      default_factory=dict[str, StreamInbox[Any]]
    )

  url: str
  timeout: timedelta | None
  """How long to wait for each reply; `None` waits for ever."""
  lazy: bool = False
  """Connect on the first request instead of on entering."""
  _ctx: Context | None = None
  lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)

  @property
  async def ctx(self):
    """Get or open the shared connection context."""
    async with self.lock:
      if self._ctx is None:
        self._ctx = await self.connect()
    return self._ctx

  async def connect(self):
    """Connect to the gateway.

    Accepts a ``ws://`` / ``wss://`` TCP URL or a ``unix://path`` Unix-socket
    path.  For Unix sockets, ``aiohttp.UnixConnector`` is used and the HTTP
    upgrade request targets the dummy host ``localhost``.

    The upgrade offers `codec.PROTOCOL`. A gateway that answers without a
    subprotocol predates negotiation and speaks v1, so it is refused too.

    Raises:
      GatewayError: if the gateway refuses the protocol or answers with another.
      NetworkError: if the gateway cannot be reached.
    """
    timeout = aiohttp.ClientTimeout()  # none of aiohttp's own: `timed` is the limit
    if self.url.startswith('unix://'):
      path = self.url[len('unix://') :]
      session = aiohttp.ClientSession(
        connector=aiohttp.UnixConnector(path=path), timeout=timeout
      )
      url = 'http://localhost/'
    else:
      session = aiohttp.ClientSession(timeout=timeout)
      url = self.url
    try:
      ws = await session.ws_connect(url, protocols=(codec.PROTOCOL,))
      if ws.protocol != codec.PROTOCOL:
        raise GatewayError(
          f'gateway answered with protocol {ws.protocol or "none (v1)"}, '
          f'expected {codec.PROTOCOL}: upgrade the gateway and its clients together'
        )
    except aiohttp.WSServerHandshakeError as e:
      await session.close()
      raise GatewayError(
        f'gateway refused the {codec.PROTOCOL} handshake ({e.status}): '
        'upgrade the gateway and its clients together'
      ) from e
    except aiohttp.ClientConnectionError as e:
      await session.close()
      raise NetworkError(
        f'Cannot reach the gateway at {self.url}: nothing was sent'
      ) from e
    except BaseException:
      await session.close()
      raise

    self._ctx = self.Context(
      ws=ws, session=session, recv_task=asyncio.create_task(self._recv_loop())
    )
    return self._ctx

  async def close(self) -> None:
    """Close the active connection and its receive task."""
    if (ctx := self._ctx) is not None and not self.lock.locked():
      async with self.lock:
        ctx.recv_task.cancel()
        await ctx.ws.close()
        await ctx.session.close()
        if self._ctx is ctx:
          self._ctx = None

  async def __aenter__(self):
    """Open the gateway connection, unless it is `lazy`."""
    if not self.lazy:
      await self.timed('the connection', self.connect())
    return self

  async def __aexit__(
    self,
    exc_type: type[BaseException] | None,
    exc_val: BaseException | None,
    exc_tb: TracebackType | None,
  ):
    """Close the gateway connection."""
    await self.close()

  async def timed(
    self, what: str, work: Awaitable[T], *, extra: timedelta = timedelta(0)
  ) -> T:
    """Await `work` for at most the timeout plus `extra`; the error names `what`.

    Raises:
      NetworkError: Time is up, or the connection dropped. The gateway may still have
        done what was asked.
    """
    seconds = None if self.timeout is None else (self.timeout + extra).total_seconds()
    try:
      return await asyncio.wait_for(work, seconds)
    except asyncio.TimeoutError as e:
      raise NetworkError(
        f'No gateway answer to {what} in time: its outcome is unknown'
      ) from e
    except ConnectionError as e:
      raise NetworkError(
        f'The gateway connection dropped during {what}: its outcome is unknown'
      ) from e

  async def call(self, req: codec.CallReq, *, extra: timedelta = timedelta(0)) -> Any:
    """Send one request, once, and await its reply for the timeout plus `extra`."""
    return await self.timed(codec.tag(req), self._call(req), extra=extra)

  async def _call(self, req: codec.CallReq) -> Any:
    """Send one request and await its correlated response."""
    ctx = await self.ctx
    fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    ctx.pending[req.id] = fut
    try:
      await ctx.ws.send_bytes(codec.encode_client(req))
      return await fut
    finally:
      ctx.pending.pop(req.id, None)

  async def subscribe(
    self,
    req: codec.StreamReq,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
  ) -> tuple[StreamInbox[Any], str]:
    """Open a bounded inbox for a remote stream. Only opening it is timed."""
    inbox = StreamInbox[Any].new(queue_size=queue_size, overflow=overflow)
    await self.timed(codec.tag(req), self._subscribe(req, inbox))
    return inbox, req.id

  async def _subscribe(self, req: codec.StreamReq, inbox: StreamInbox[Any]):
    """Register the inbox and send the stream request."""
    ctx = await self.ctx
    ctx.subs[req.id] = inbox
    try:
      await ctx.ws.send_bytes(codec.encode_client(req))
    except BaseException:
      ctx.subs.pop(req.id, None)
      raise

  async def unsubscribe(self, mid: str) -> None:
    """Cancel a remote stream and remove its local inbox.

    A stream whose connection is gone has nothing to cancel.
    """
    if (ctx := self._ctx) is not None:
      # Send before removing so the server frame doesn't arrive after we've
      # already dropped the queue reference.
      req = codec.UnsubMsg(id=mid)
      await self.timed(codec.tag(req), ctx.ws.send_bytes(codec.encode_client(req)))
      ctx.subs.pop(mid, None)

  async def _recv_loop(self) -> None:
    """Dispatch incoming replies and stream messages to their consumers."""
    ctx = await self.ctx
    try:
      async for msg in ctx.ws:
        if msg.type != aiohttp.WSMsgType.BINARY:
          continue
        m = codec.decode_server(msg.data)
        match m:
          case codec.ErrMsg():
            fut = ctx.pending.pop(m.id, None)
            if fut and not fut.done():
              fut.set_exception(codec.decode_exception(m))
          case codec.EndMsg():
            inbox = ctx.subs.pop(m.id, None)
            if inbox:
              if m.error:
                inbox.fail(codec.decode_exception(m))
              else:
                inbox.close()
          case (
            codec.DepthDataMsg() | codec.EstimatedDepthDataMsg() | codec.TradesDataMsg()
          ):
            inbox = ctx.subs.get(m.id)
            if inbox and not inbox.push(m):
              ctx.subs.pop(m.id, None)
          case _:
            fut = ctx.pending.pop(m.id, None)
            if fut and not fut.done():
              fut.set_result(m)
    finally:
      # Connection dropped (however the loop ended: clean close, error, or
      # cancellation): drop the cached context so the next `.ctx` access
      # reconnects instead of reusing a dead socket forever.
      if self._ctx is ctx:
        self._ctx = None
      # Unblock all callers so they don't hang forever.
      err = NetworkError(
        'The gateway connection dropped: the outcome of an unanswered request is unknown'
      )
      for fut in ctx.pending.values():
        if not fut.done():
          fut.set_exception(err)
      ctx.pending.clear()
      for inbox in ctx.subs.values():
        inbox.fail(err)
      ctx.subs.clear()
      try:
        await ctx.ws.close()
      except Exception:
        log.exception('websocket close failed during connection cleanup')
      try:
        await ctx.session.close()
      except Exception:
        log.exception('session close failed during connection cleanup')


@dataclass
class ProxyMarket(Market):
  """A market forwarding calls to the gateway over WebSocket.

  `id` is the address this proxy was resolved with,
  `<account_id>:<exchange_id>:<market_id>`, and routes every request. `venue_id` is
  the venue the gateway-side object reports (e.g. `'hyperliquid'` for an
  account named `hl`), as with the direct SDK.
  """

  _conn: Connection
  _account_id: str
  _exchange_id: str
  _market_id: str
  _venue_id: VenueId

  @property
  def account_id(self) -> str:
    """Account key this market is addressed with through the gateway."""
    return self._account_id

  @property
  def venue_id(self) -> VenueId:
    """Venue reported by the gateway at resolution, e.g. `'hyperliquid'`; not the account key."""
    return self._venue_id

  @property
  def exchange_id(self) -> str:
    """Exchange ID as addressed through the gateway."""
    return self._exchange_id

  @property
  def market_id(self) -> str:
    """Market ID as addressed through the gateway."""
    return self._market_id

  def _mid(self) -> str:
    """Allocate a request correlation ID."""
    return str(uuid4())

  # ── Market ────────────────────────────────────────────────────────────

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """Forward depth through the gateway."""
    resp: codec.DepthResp = await self._conn.call(
      codec.DepthReq(
        id=self._mid(), market_id=self.id, levels=levels, settings=settings
      )
    )
    return resp.book

  @asynccontextmanager
  async def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ):
    """Forward depth stream through the gateway.

    Every call is its own remote subscription under a fresh request ID, so two
    streams on one market with different `settings` never share an inbox.
    """
    inbox, sub_id = await self._conn.subscribe(
      codec.DepthStreamReq(
        id=self._mid(),
        market_id=self.id,
        levels=levels,
        queue_size=queue_size,
        overflow=overflow,
        settings=settings,
      ),
      queue_size=queue_size,
      overflow=overflow,
    )
    try:

      async def gen() -> AsyncIterable[Book]:
        """Yield remote results to the SDK consumer."""
        async for item in inbox:
          if not isinstance(item, codec.DepthDataMsg):
            raise RuntimeError(f'Unexpected depth stream item type {type(item)}')
          yield item.book

      yield gen()
    finally:
      await self._conn.unsubscribe(sub_id)

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Forward rules through the gateway."""
    resp: codec.RulesResp = await self._conn.call(
      codec.RulesReq(id=self._mid(), market_id=self.id, refetch=refetch)
    )
    return resp.rules

  async def fees(self, *, refetch: bool = False) -> Fees:
    """Fetch account rates without falling back to public rules."""
    resp: codec.FeesResp = await self._conn.call(
      codec.FeesReq(id=self._mid(), market_id=self.id, refetch=refetch)
    )
    return resp.fees

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Fetch historical candles; the venue validates interval support."""

    async def gen():
      """Expose the gateway response as an SDK page."""
      resp: codec.CandlesResp = await self._conn.call(
        codec.CandlesReq(
          id=self._mid(), market_id=self.id, interval=interval, start=start, end=end
        )
      )
      yield resp.candles

    return PaginatedResponse(gen())

  async def open_orders(self) -> Sequence[OrderState]:
    """Forward open orders through the gateway."""
    resp: codec.OpenOrdersResp = await self._conn.call(
      codec.OpenOrdersReq(id=self._mid(), market_id=self.id)
    )
    return resp.orders

  async def query_order(self, id: str) -> OrderState | None:
    """Forward query order through the gateway."""
    resp: codec.QueryOrderResp = await self._conn.call(
      codec.QueryOrderReq(id=self._mid(), market_id=self.id, order_id=id)
    )
    return resp.order

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """Forward trades history through the gateway."""

    async def gen():
      """Yield remote results to the SDK consumer."""
      resp: codec.TradesHistoryResp = await self._conn.call(
        codec.TradesHistoryReq(id=self._mid(), market_id=self.id, start=start, end=end)
      )
      yield resp.trades

    return PaginatedResponse(gen())

  @asynccontextmanager
  async def estimated_depth_stream(self):
    """Forward the gateway's estimates: it holds the feeds and combines them."""
    inbox, sub_id = await self._conn.subscribe(
      codec.EstimatedDepthStreamReq(id=self._mid(), market_id=self.id),
      queue_size=1,
      overflow='latest',
    )
    try:

      async def gen() -> AsyncIterable[Depth]:
        """Yield remote estimates to the SDK consumer."""
        async for item in inbox:
          if not isinstance(item, codec.EstimatedDepthDataMsg):
            raise RuntimeError(f'Unexpected estimate stream item type {type(item)}')
          yield item.depth

      yield gen()
    finally:
      await self._conn.unsubscribe(sub_id)

  @asynccontextmanager
  async def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ):
    """Forward trades stream through the gateway.

    Every call is its own remote subscription, so streams with different `settings`
    never share an inbox.
    """
    inbox, sub_id = await self._conn.subscribe(
      codec.TradesStreamReq(
        id=self._mid(),
        market_id=self.id,
        queue_size=queue_size,
        overflow=overflow,
        settings=settings,
      ),
      queue_size=queue_size,
      overflow=overflow,
    )
    try:

      async def gen() -> AsyncIterable[Trade]:
        """Yield remote results to the SDK consumer."""
        async for item in inbox:
          if not isinstance(item, codec.TradesDataMsg):
            raise RuntimeError(f'Unexpected trades stream item type {type(item)}')
          yield item.trade

      yield gen()
    finally:
      await self._conn.unsubscribe(sub_id)

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Forward place order through the gateway; the gateway's market confirms.

    Raises:
      NetworkError: No reply within the timeout plus `confirm`; the order may be live.
    """
    resp: codec.PlaceOrderResp = await self._conn.call(
      codec.PlaceOrderReq(
        id=self._mid(),
        market_id=self.id,
        order=order,
        settings=settings,
        confirm=confirm.total_seconds() if confirm is not None else msgspec.UNSET,
      ),
      extra=confirm or timedelta(0),
    )
    return resp.response

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Forward cancel order through the gateway."""
    resp: codec.CancelOrderResp = await self._conn.call(
      codec.CancelOrderReq(
        id=self._mid(), market_id=self.id, order_id=id, settings=settings
      )
    )
    return resp.result

  async def cancel_orders(self, ids: Sequence[str], *, settings: Settings = {}) -> Any:
    """Forward cancel orders through the gateway."""
    return await asyncio.gather(
      *[self.cancel_order(id, settings=settings) for id in ids]
    )

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Forward replace order through the gateway."""
    resp: codec.ReplaceOrderResp = await self._conn.call(
      codec.ReplaceOrderReq(
        id=self._mid(), market_id=self.id, order_id=id, order=order, settings=settings
      )
    )
    return resp.response

  async def replace_orders(
    self, orders: Sequence[tuple[str, Order]], *, settings: Settings = {}
  ) -> Sequence[OrderResponse | Exception]:
    """Forward replace orders through the gateway as one call, keeping the venue's bulk modify."""
    resp: codec.ReplaceOrdersResp = await self._conn.call(
      codec.ReplaceOrdersReq(
        id=self._mid(),
        market_id=self.id,
        orders=[codec.ReplaceEntry(order_id=id, order=o) for id, o in orders],
        settings=settings,
      )
    )
    return [replace_outcome(r) for r in resp.results]

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Forward cancel open orders through the gateway."""
    resp: codec.CancelOpenOrdersResp = await self._conn.call(
      codec.CancelOpenOrdersReq(id=self._mid(), market_id=self.id, settings=settings)
    )
    return resp.result

  async def cancel_all_after(self, after: timedelta) -> CancelAfter:
    """Forward cancel all after through the gateway.

    Raises:
      NetworkError: No reply within the timeout; the timer's state is unknown.
    """
    resp: codec.CancelAfterResp = await self._conn.call(
      codec.CancelAfterReq(id=self._mid(), market_id=self.id, after=after)
    )
    return resp.timer


@dataclass
class ProxySpotMarket(ProxyMarket, SpotMarket):
  """A spot market with balance RPCs."""

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """Forward spot rules, with the pair's asset IDs, through the gateway.

    Raises:
      ValueError: The gateway-side market answered rules without asset IDs.
    """
    rules = await super().rules(refetch=refetch)
    if not isinstance(rules, SpotRules):
      raise ValueError(f'market {self.id} answered rules without base and quote')
    return rules

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """Forward spot balances through the gateway."""
    resp: codec.BalancesResp = await self._conn.call(
      codec.BalancesReq(id=self._mid(), market_id=self.id, ttl=ttl)
    )
    return resp.balances

  async def margin(self, *, ttl: timedelta | None = None) -> CashMargin:
    """Forward the margin snapshot in one request; its methods run here.

    Raises:
      ValueError: The gateway is older than this request.
      NetworkError: So is one of SDK 5.3 or earlier, but it only leaves the call to time out.
    """
    resp: codec.CashMarginResp = await self._conn.call(
      codec.MarginReq(id=self._mid(), market_id=self.id, ttl=ttl)
    )
    return resp.margin


@dataclass
class ProxyMarginMarket(ProxyMarket, MarginMarket):
  """A margin market (kind `'margin'`, or the base of a perpetual) with position and
  margin RPCs."""

  _collateral_id: str | None = field(default=None, init=False, repr=False)
  """Cached `collateral_id()`."""

  async def position(self, *, ttl: timedelta | None = None) -> Position:
    """Forward position through the gateway."""
    resp: codec.PositionResp = await self._conn.call(
      codec.PositionReq(id=self._mid(), market_id=self.id, ttl=ttl)
    )
    return resp.position

  async def available_notional(self, *, ttl: timedelta | None = None) -> Decimal:
    """Forward available notional through the gateway."""
    resp: codec.AvailableNotionalResp = await self._conn.call(
      codec.AvailableNotionalReq(id=self._mid(), market_id=self.id, ttl=ttl)
    )
    return resp.value

  async def remaining_position_limit(
    self, *, ttl: timedelta | None = POSITION_LIMIT_TTL
  ) -> RemainingPositionLimit:
    """Forward the remaining position limit through the gateway."""
    resp: codec.RemainingPositionLimitResp = await self._conn.call(
      codec.RemainingPositionLimitReq(id=self._mid(), market_id=self.id, ttl=ttl)
    )
    return resp.limit

  async def margin(self, *, ttl: timedelta | None = None) -> LeveragedMargin:
    """Forward the margin snapshot in one request; its methods run here.

    Raises:
      ValueError: The gateway is older than this request.
      NetworkError: So is one of SDK 5.3 or earlier, but it only leaves the call to time out.
    """
    resp: codec.LeveragedMarginResp = await self._conn.call(
      codec.MarginReq(id=self._mid(), market_id=self.id, ttl=ttl)
    )
    return resp.margin

  async def collateral_id(self) -> str:
    """Forward the collateral ID through the gateway, caching it after the first call."""
    if self._collateral_id is None:
      resp: codec.CollateralIdResp = await self._conn.call(
        codec.CollateralIdReq(id=self._mid(), market_id=self.id)
      )
      self._collateral_id = resp.value
    return self._collateral_id

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """Forward account leverage through the gateway, which keeps the shared answers."""
    resp: codec.LeverageResp = await self._conn.call(
      codec.LeverageReq(id=self._mid(), market_id=self.id, ttl=ttl)
    )
    return resp.value

  async def set_leverage(self, leverage: Decimal):
    """Forward the leverage setting through the gateway."""
    await self._conn.call(
      codec.SetLeverageReq(id=self._mid(), market_id=self.id, leverage=leverage)
    )

  async def collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Forward the margin bucket backing this market through the gateway.

    Raises:
      ValueError: The gateway answered a bucket without margin fields.
    """
    resp: codec.CollateralResp = await self._conn.call(
      codec.CollateralReq(id=self._mid(), market_id=self.id, ttl=ttl)
    )
    if not isinstance(resp.collateral, PerpCollateral):
      raise ValueError(f'market {self.id} answered collateral without margin fields')
    return resp.collateral

  def interest_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[InterestPayment]:
    """Not carried by gateway protocol v2: read interest with a direct SDK."""
    raise NotImplementedError(
      f'Interest payments are not carried by {codec.PROTOCOL} [{self.id}].'
    )


@dataclass
class ProxyPerpMarket(ProxyMarginMarket, PerpMarket):
  """A perpetual market with funding RPCs on top of the margin ones."""

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """Forward index through the gateway."""
    resp: codec.IndexResp = await self._conn.call(
      codec.IndexReq(id=self._mid(), market_id=self.id, settings=settings)
    )
    return resp.value

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """Forward next funding through the gateway."""
    resp: codec.NextFundingResp = await self._conn.call(
      codec.NextFundingReq(id=self._mid(), market_id=self.id, ttl=ttl)
    )
    return resp.rate

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Forward funding rates through the gateway."""

    async def gen():
      """Yield remote results to the SDK consumer."""
      resp: codec.FundingRatesResp = await self._conn.call(
        codec.FundingRatesReq(id=self._mid(), market_id=self.id, start=start, end=end)
      )
      yield resp.rates

    return PaginatedResponse(gen())

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """Forward funding payments through the gateway."""

    async def gen():
      """Yield remote results to the SDK consumer."""
      resp: codec.FundingPaymentsResp = await self._conn.call(
        codec.FundingPaymentsReq(
          id=self._mid(), market_id=self.id, start=start, end=end
        )
      )
      yield resp.payments

    return PaginatedResponse(gen())

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """Forward perp position through the gateway."""
    resp: codec.PerpPositionResp = await self._conn.call(
      codec.PerpPositionReq(id=self._mid(), market_id=self.id, ttl=ttl)
    )
    return resp.position

  async def collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Forward collateral through the gateway."""
    return await self.perp_collateral(ttl=ttl)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """Forward perp collateral through the gateway."""
    resp: codec.PerpCollateralResp = await self._conn.call(
      codec.PerpCollateralReq(id=self._mid(), market_id=self.id, ttl=ttl)
    )
    return resp.collateral


@dataclass
class ProxyExchange(Exchange):
  """An exchange constructing markets and forwarding bulk calls.

  `id` is the address `<account_id>:<exchange_id>` that routes every request;
  `venue_id` is the venue the gateway reported when the exchange was resolved.
  """

  _conn: Connection
  _account_id: str
  _exchange_id: str
  _venue_id: VenueId

  @property
  def account_id(self) -> str:
    """Account key this exchange is addressed with through the gateway."""
    return self._account_id

  @property
  def venue_id(self) -> VenueId:
    """Venue reported by the gateway at resolution, e.g. `'hyperliquid'`; not the account key."""
    return self._venue_id

  @property
  def exchange_id(self) -> str:
    """Exchange ID as addressed through the gateway."""
    return self._exchange_id

  async def market(self, market_id: str, /) -> Market:
    """Construct a market proxy without a round trip; the gateway resolves on use."""
    return ProxyMarket(
      self._conn, self._account_id, self._exchange_id, market_id, self._venue_id
    )

  async def markets(self) -> Sequence[str]:
    """Forward markets through the gateway."""
    resp: codec.MarketsResp = await self._conn.call(
      codec.MarketsReq(
        id=str(uuid4()), account_id=self._account_id, exchange_id=self._exchange_id
      )
    )
    return resp.markets

  async def tickers(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, Ticker]:
    """Fetch native bulk tickers, including both volume fields."""
    resp: codec.TickersResp = await self._conn.call(
      codec.TickersReq(
        id=str(uuid4()),
        account_id=self._account_id,
        exchange_id=self._exchange_id,
        markets=list(markets) if markets is not None else None,
        settings=settings,
        ttl=ttl,
      )
    )
    return resp.tickers

  async def volume_quota(self, *, ttl: timedelta | None = None) -> VolumeQuota | None:
    """Forward the account's volume quota through the gateway."""
    resp: codec.VolumeQuotaResp = await self._conn.call(
      codec.VolumeQuotaReq(
        id=str(uuid4()),
        account_id=self._account_id,
        exchange_id=self._exchange_id,
        ttl=ttl,
      )
    )
    return resp.quota


@dataclass
class ProxySpotExchange(ProxyExchange, SpotExchange):
  """A spot exchange constructing spot market proxies."""

  async def market(self, market_id: str, /) -> SpotMarket:
    """Borrow a spot market on this connection."""
    return ProxySpotMarket(
      self._conn, self._account_id, self._exchange_id, market_id, self._venue_id
    )

  async def balance(self, asset: str, /, *, ttl: timedelta | None = None) -> Balance:
    """Forward one asset's balance through the gateway."""
    resp: codec.BalanceResp = await self._conn.call(
      codec.BalanceReq(
        id=str(uuid4()),
        account_id=self._account_id,
        exchange_id=self._exchange_id,
        asset=asset,
        ttl=ttl,
      )
    )
    return resp.balance


@dataclass
class ProxyMarginExchange(ProxyExchange, MarginExchange):
  """A margin exchange (kind `'margin'`) constructing margin market proxies."""

  async def market(self, market_id: str, /) -> MarginMarket:
    """Borrow a margin market on this connection."""
    return ProxyMarginMarket(
      self._conn, self._account_id, self._exchange_id, market_id, self._venue_id
    )

  async def collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """Forward the exchange's pool, or a market's bucket, through the gateway.

    Raises:
      ValueError: The gateway answered a pool without margin fields.
    """
    if market_id is not None:
      market = await self.market(market_id)
      return await market.collateral(ttl=ttl)
    resp: codec.CollateralResp = await self._conn.call(
      codec.ExchangeCollateralReq(
        id=str(uuid4()),
        account_id=self._account_id,
        exchange_id=self._exchange_id,
        ttl=ttl,
      )
    )
    if not isinstance(resp.collateral, PerpCollateral):
      raise ValueError(f'exchange {self.id} answered collateral without margin fields')
    return resp.collateral


@dataclass
class ProxyPerpExchange(ProxyMarginExchange, PerpExchange):
  """A perpetual exchange constructing perpetual market proxies."""

  async def market(self, market_id: str, /) -> PerpMarket:
    """Borrow a perpetual market on this connection."""
    return ProxyPerpMarket(
      self._conn, self._account_id, self._exchange_id, market_id, self._venue_id
    )

  async def perp_stats(
    self,
    markets: Collection[str] | None = None,
    *,
    settings: Settings = {},
    ttl: timedelta | None = None,
  ) -> Mapping[str, PerpStats]:
    """Fetch native bulk funding and pricing statistics."""
    resp: codec.PerpStatsResp = await self._conn.call(
      codec.PerpStatsReq(
        id=str(uuid4()),
        account_id=self._account_id,
        exchange_id=self._exchange_id,
        markets=list(markets) if markets is not None else None,
        settings=settings,
        ttl=ttl,
      )
    )
    return resp.stats

  async def collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """Preserve perpetual margin fields for generic collateral callers."""
    return await self.perp_collateral(market_id, ttl=ttl)

  async def perp_collateral(
    self, market_id: str | None = None, /, *, ttl: timedelta | None = None
  ) -> PerpCollateral:
    """Forward perp collateral through the gateway."""
    if market_id is not None:
      market = await self.market(market_id)
      return await market.perp_collateral(ttl=ttl)
    resp: codec.PerpCollateralResp = await self._conn.call(
      codec.ExchangePerpCollateralReq(
        id=str(uuid4()),
        account_id=self._account_id,
        exchange_id=self._exchange_id,
        ttl=ttl,
      )
    )
    return resp.collateral


async def resolve_exchange(
  conn: Connection,
  cache: dict[str, ProxyExchange],
  *,
  account_id: str,
  exchange_id: str,
) -> ProxyExchange:
  """Resolve an exchange at the gateway once per address, then reuse the proxy.

  One `ExchangeReq` round trip returns the product type and the venue. Failed
  resolutions are not cached.
  """
  address = f'{account_id}:{exchange_id}'
  if (exchange := cache.get(address)) is None:
    resp: codec.ExchangeResp = await conn.call(
      codec.ExchangeReq(id=str(uuid4()), account_id=account_id, exchange_id=exchange_id)
    )
    match resp.type:
      case 'perp':
        cls = ProxyPerpExchange
      case 'margin':
        cls = ProxyMarginExchange
      case 'spot':
        cls = ProxySpotExchange
    exchange = cls(conn, account_id, exchange_id, resp.venue_id)
    cache[address] = exchange
  return exchange


def require_perp(exchange: Exchange) -> PerpExchange:
  """Require a perpetual product before exposing perpetual operations."""
  if not is_perp(exchange):
    raise ValueError(f'Exchange {exchange.id} is not perpetual')
  return exchange


def require_spot(exchange: Exchange) -> SpotExchange:
  """Require a spot product before exposing spot balances."""
  if not is_spot(exchange):
    raise ValueError(f'Exchange {exchange.id} is not spot')
  return exchange


@dataclass
class ProxyVenue(TradingVenue):
  """A TradingVenue that resolves ProxyExchanges and forwards list calls.

  `id` is the account key that routes every request; `venue_id` is the venue
  the gateway reported when the venue was resolved.
  """

  _conn: Connection
  _account_id: str
  _venue_id: VenueId
  _exchanges: dict[str, ProxyExchange] = field(
    default_factory=dict[str, ProxyExchange], repr=False
  )
  """Resolved exchanges by address, shared with the owning `ProxySDK`."""

  @property
  def account_id(self) -> str:
    """Account key addressing this venue through the gateway."""
    return self._account_id

  @property
  def venue_id(self) -> VenueId:
    """Venue reported by the gateway at resolution, e.g. `'hyperliquid'`; not the account key."""
    return self._venue_id

  async def exchange(self, exchange_id: str, /) -> Exchange:
    """Resolve product type at the gateway instead of guessing from the ID."""
    return await resolve_exchange(
      self._conn, self._exchanges, account_id=self._account_id, exchange_id=exchange_id
    )

  async def perp_exchange(self, exchange_id: str, /) -> PerpExchange:
    """Require a perpetual product before exposing perpetual operations."""
    return require_perp(await self.exchange(exchange_id))

  async def spot_exchange(self, exchange_id: str, /) -> SpotExchange:
    """Require a spot product before exposing spot balances."""
    return require_spot(await self.exchange(exchange_id))

  async def exchanges(self) -> Sequence[ExchangeDescription]:
    """Forward exchanges through the gateway."""
    resp: codec.ExchangesResp = await self._conn.call(
      codec.ExchangesReq(id=str(uuid4()), account_id=self._account_id)
    )
    return resp.exchanges


@dataclass
class ProxySDK(TradingMarkets):
  """TradingMarkets backed by the SDK gateway WebSocket.

  IDs passed in are account-based addresses (`<account_id>:<exchange_id>:<market_id>`)
  and remain the proxies' `id`s. Resolving a venue or exchange (and so a market) makes
  one round trip, which reports the venue exposed as `venue_id`; resolutions are
  cached per address for the lifetime of this object.
  """

  _conn: Connection | Mapping[str, Connection]
  """The gateway of every account, or each account's own."""
  _venues: dict[str, ProxyVenue] = field(
    default_factory=dict[str, ProxyVenue], init=False, repr=False
  )
  """Resolved venues by account key."""
  _exchanges: dict[str, ProxyExchange] = field(
    default_factory=dict[str, ProxyExchange], init=False, repr=False
  )
  """Resolved exchanges by `<account_id>:<exchange_id>`."""

  @classmethod
  def at(
    cls,
    url: str = f'unix://{DEFAULT_SOCKET}',
    *,
    timeout: timedelta | None = timedelta(minutes=1),
  ) -> 'ProxySDK':
    """Construct a remote SDK at a Unix socket or WebSocket URL.

    Args:
      timeout: How long connecting, and each request, waits for the gateway before
        raising `NetworkError`; `None` waits for ever. An order's `confirm` is added to
        it. An open stream is not timed.
    """
    return cls(Connection(url, timeout))

  @classmethod
  def load(
    cls,
    path: Path | str = 'sdk.toml',
    *,
    timeout: timedelta | None = timedelta(minutes=1),
  ) -> 'ProxySDK':
    """Construct a remote SDK over the gateways of a config file, each account through
    the one that serves it.

    Each gateway is connected to on its first request, so one that is down fails the
    requests of its own accounts only. Credentials are not read.

    Args:
      path: The TOML file the gateways were started with.
      timeout: As in `at`.
    """
    conns: dict[str, Connection] = {}
    for config in gateway_configs(Path(path)).values():
      conn = Connection(f'unix://{config.socket}', timeout, lazy=True)
      conns |= {account: conn for account in config.accounts}
    return cls(conns)

  def _connections(self) -> list[Connection]:
    """Every gateway's connection, once."""
    if isinstance(self._conn, Connection):
      return [self._conn]
    else:
      return list({conn.url: conn for conn in self._conn.values()}.values())

  def _connection(self, account_id: str) -> Connection:
    """The connection of the gateway that serves the account."""
    if isinstance(self._conn, Connection):
      return self._conn
    elif account_id in self._conn:
      return self._conn[account_id]
    else:
      raise ValueError(f'No account found for venue id: {account_id}')

  def resources(self):
    """Own the gateway connections through the SDK lifecycle."""
    return self._connections()

  async def venues(self) -> Sequence[str]:
    """Join the venues of every gateway."""
    async with managed_tasks(
      conn.call(codec.VenuesReq(id=str(uuid4()))) for conn in self._connections()
    ) as calls:
      replies: list[codec.VenuesResp] = await asyncio.gather(*calls)
    return [venue for reply in replies for venue in reply.venues]

  async def venue(self, id: str, /) -> TradingVenue:
    """Resolve an account's venue at the gateway once, then reuse the proxy."""
    if (venue := self._venues.get(id)) is None:
      conn = self._connection(id)
      resp: codec.VenueResp = await conn.call(
        codec.VenueReq(id=str(uuid4()), account_id=id)
      )
      venue = ProxyVenue(conn, id, resp.venue_id, self._exchanges)
      self._venues[id] = venue
    return venue

  async def exchange(self, id: str, /) -> Exchange:
    """Resolve an exchange in one round trip, skipping venue resolution."""
    qualified = QualifiedExchangeId.parse(id)
    return await resolve_exchange(
      self._connection(qualified.account_id),
      self._exchanges,
      account_id=qualified.account_id,
      exchange_id=qualified.exchange_id,
    )

  async def perp_exchange(self, id: str, /) -> PerpExchange:
    """Resolve an exchange and require a perpetual product."""
    qualified = QualifiedExchangeId.parse(id)
    return require_perp(
      await resolve_exchange(
        self._connection(qualified.account_id),
        self._exchanges,
        account_id=qualified.account_id,
        exchange_id=qualified.exchange_id,
      )
    )

  async def spot_exchange(self, id: str, /) -> SpotExchange:
    """Resolve an exchange and require a spot product."""
    qualified = QualifiedExchangeId.parse(id)
    return require_spot(
      await resolve_exchange(
        self._connection(qualified.account_id),
        self._exchanges,
        account_id=qualified.account_id,
        exchange_id=qualified.exchange_id,
      )
    )

  async def spot_market(self, id: str, /) -> SpotMarket:
    """Resolve a spot market through its exchange: one round trip, then cached."""
    qualified = QualifiedMarketId.parse(id)
    exchange = require_spot(
      await resolve_exchange(
        self._connection(qualified.account_id),
        self._exchanges,
        account_id=qualified.account_id,
        exchange_id=qualified.exchange_id,
      )
    )
    return await exchange.market(qualified.market_id)

  async def market(self, id: str, /) -> Market:
    """Resolve a market through its exchange: one round trip, then cached."""
    qualified = QualifiedMarketId.parse(id)
    exchange = await resolve_exchange(
      self._connection(qualified.account_id),
      self._exchanges,
      account_id=qualified.account_id,
      exchange_id=qualified.exchange_id,
    )
    return await exchange.market(qualified.market_id)

  async def perp_market(self, id: str, /) -> PerpMarket:
    """Resolve a perpetual market through its exchange: one round trip, then cached."""
    qualified = QualifiedMarketId.parse(id)
    exchange = require_perp(
      await resolve_exchange(
        self._connection(qualified.account_id),
        self._exchanges,
        account_id=qualified.account_id,
        exchange_id=qualified.exchange_id,
      )
    )
    return await exchange.market(qualified.market_id)


def replace_outcome(result: codec.ReplaceResult) -> OrderResponse | Exception:
  """Rebuild one `replace_orders` entry: its response, or its error as the SDK exception class."""
  if result.response is not None:
    return result.response
  else:
    return codec.decode_exception(result)
