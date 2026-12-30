"""Order entry over KuCoin's trade WebSocket, with REST whenever the socket is not ready.

KuCoin accepts place and cancel on a persistent, authenticated WebSocket
(`wss://wsapi.kucoin.com`, `/v2/private` for a Unified Trading Account, `/v1/private`
for Classic). It shares the REST order quota and skips the per-request HTTP overhead, and
each reply carries the gateway's receive and send times (`inTime`, `outTime`).

The transport is chosen per client (`OrderTransport`), `'ws'` by default. With `'ws'`:

1. An order or cancel goes over the socket only when it is already connected and
   logged in. Otherwise it goes over REST and the socket connects in the background,
   pausing `RECONNECT_PAUSE` before every attempt after the first, as KuCoin asks.
2. A failure before the frame is sent (login refused, connection gone) falls back to
   REST: nothing reached KuCoin.
3. A failure after the frame may have been sent never re-sends it. A placement raises
   `Unacknowledged`, which `NativeMarket.place_order` reconciles by its client order ID
   over REST; a cancel, which is idempotent, is retried once over REST. Either way the
   connection is aborted at once, so the next order uses REST until a fresh one is up.
4. A reply is awaited for at most `CANCEL_DEADLINE` (cancel) or `PLACE_DEADLINE`
   (placement), far below typed-kucoin's 10 s connection timeout, so a socket that went
   silent while still counting as open costs about a second before REST takes over.

References:
  - [UTA WebSocket Add Order](https://www.kucoin.com/docs-new/3470344w0)
  - [Classic WebSocket Add Order](https://www.kucoin.com/docs-new/3470252w0)
"""

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing_extensions import (
  Any,
  AsyncIterator,
  Awaitable,
  Callable,
  Generic,
  Literal,
  Mapping,
  Protocol,
  TypedDict,
  TypeVar,
  cast,
  get_args,
)

from typed_kucoin import KuCoin
from typed_kucoin.core.transport.trade_ws import TradeSocketClient
from tribulnation.sdk.core import NetworkError

T = TypeVar('T')
Data = TypeVar('Data', bound=Mapping[str, Any])
logger = logging.getLogger(__name__)

OrderTransport = Literal['rest', 'ws']
"""How orders and cancels are sent: REST only, or the trade WebSocket with REST as the
fallback whenever the socket is not ready."""
Line = Literal['classic', 'uta']
"""Which order-entry connection: Classic (`/v1/private`) or UTA (`/v2/private`)."""
TRANSPORT_ENV = 'KUCOIN_ORDER_TRANSPORT'
"""Environment variable read when `KucoinMarket.new` gets no `order_transport`."""
DEFAULT_TRANSPORT: OrderTransport = 'ws'
"""The trade WebSocket, with REST whenever it is not logged in. A few market makers on one
account reach KuCoin's REST user-level throttle (`429000`); on the socket they have not, in
live use on a Classic account. `'rest'` stays available, per client or through
`TRANSPORT_ENV`."""
RECONNECT_PAUSE = 5.0
"""Seconds to wait before connecting again after a drop or a failed attempt; KuCoin asks
clients to wait 3-5 s."""
CANCEL_DEADLINE = 1.0
"""Seconds a cancel waits for its socket reply before it is re-sent over REST (REST p50 is
about 16 ms from the colo VM, so a second only passes when the socket is stalled)."""
PLACE_DEADLINE = 2.0
"""Seconds a placement waits for its socket reply before it counts as `Unacknowledged` and
is looked up over REST."""


class Frame(TypedDict, Generic[Data]):
  """The part of a trade WebSocket reply this module reads."""

  data: Data
  """The result, shaped like the matching REST endpoint's."""
  inTime: datetime
  """When KuCoin's gateway received the request."""
  outTime: datetime
  """When KuCoin's gateway sent the reply."""


class Call(Protocol):
  """The client's error-translating request seam (`Mixin.call`)."""

  def __call__(self, fn: Callable[[], Awaitable[T]], /) -> Awaitable[T]: ...


class Unacknowledged(Exception):
  """An order frame may have reached KuCoin, but no reply came back: the order may rest.

  Raised only after the frame was handed to the socket. It never leaves the package:
  `place_order` looks the order up by its client order ID, and raises `NetworkError` if
  that settles nothing.
  """


def env_transport() -> OrderTransport:
  """The transport named by `KUCOIN_ORDER_TRANSPORT`, else `DEFAULT_TRANSPORT`.

  Raises:
    ValueError: The variable is set to something other than `rest` or `ws`.
  """
  value = os.environ.get(TRANSPORT_ENV, DEFAULT_TRANSPORT).strip().lower()
  if value in get_args(OrderTransport):
    return cast(OrderTransport, value)
  else:
    raise ValueError(f'{TRANSPORT_ENV} must be "rest" or "ws", not {value!r}')


def stamped(frame: Frame[Data]) -> Data:
  """The reply's `data`, with the gateway's `inTime` and `outTime` added beside its fields.

  The result keeps every key the REST answer has, so callers reading the order ID read it
  the same way on both transports; `inTime` is only present on WebSocket answers.
  """
  return cast(
    Data, {**frame['data'], 'inTime': frame['inTime'], 'outTime': frame['outTime']}
  )


def alive(conn: TradeSocketClient) -> bool:
  """Whether the connection is open and logged in right now, without connecting."""
  future = conn.conn.ctx_future
  return (
    future.done()
    and not future.cancelled()
    and future.exception() is None
    and future.result().alive
  )


@dataclass(kw_only=True)
class OrderSockets:
  """The account's two order-entry connections and when to use them."""

  client: KuCoin
  call: Call
  transport: OrderTransport = DEFAULT_TRANSPORT
  opening: dict[Line, asyncio.Task[None]] = field(
    default_factory=dict[Line, 'asyncio.Task[None]']
  )
  """The background connect of each connection, while one runs."""
  attempted: set[Line] = field(default_factory=set[Line])
  """Connections connected at least once: every later connect pauses first."""

  def connection(self, line: Line) -> TradeSocketClient:
    """The typed client's connection for `line`."""
    if line == 'uta':
      return self.client.uta_trade_ws_client
    else:
      return self.client.trade_ws_client

  def ready(self, line: Line) -> TradeSocketClient | None:
    """The connection when the transport is `'ws'` and it is logged in.

    When it is not, a background connect starts (unless one is running), so a later
    order can use it; this order goes over REST.
    """
    if self.transport == 'ws':
      conn = self.connection(line)
      if alive(conn):
        return conn
      task = self.opening.get(line)
      if task is None or task.done():
        pause = RECONNECT_PAUSE if line in self.attempted else 0.0
        self.attempted.add(line)
        self.opening[line] = asyncio.create_task(self.connect(line, pause))

  async def connect(self, line: Line, pause: float):
    """Connect and log in in the background; a failure is logged and retried by the
    next order."""
    await asyncio.sleep(pause)
    try:
      await self.connection(line).open()
    except Exception as exc:
      logger.warning('KuCoin %s trade WebSocket did not connect: %r', line, exc)
    else:
      logger.info('KuCoin %s trade WebSocket connected', line)

  async def opened(self, line: Line) -> TradeSocketClient | None:
    """The logged-in connection to send on, or `None` to use REST.

    A failure here happens before anything is sent, so REST is safe.
    """
    if (conn := self.ready(line)) is not None:
      try:
        await conn.open()
      except Exception as exc:
        logger.warning('KuCoin %s trade WebSocket unusable, using REST: %r', line, exc)
      else:
        return conn

  async def reply(
    self, ws: Callable[[], Awaitable[Frame[Data]]], *, deadline: float
  ) -> Frame[Data]:
    """Send over the socket and wait at most `deadline` seconds for the reply.

    Raises:
      NetworkError: No reply in time, or the connection failed; the outcome is unknown.
    """
    try:
      return await asyncio.wait_for(self.call(ws), deadline)
    except TimeoutError as exc:
      raise NetworkError(
        f'No KuCoin trade WebSocket reply within {deadline:g}s; the outcome is unknown.'
      ) from exc

  async def drop(self, conn: TradeSocketClient):
    """Abort a connection that lost a reply, so later orders use REST until a fresh
    one is up; calls still waiting on it fail with `NetworkError`.

    The TCP connection is aborted rather than closed with a handshake: a stalled or
    black-holed peer would hold a graceful close for websockets' `close_timeout` (10 s),
    and the REST retry waits on this.
    """
    future = conn.conn.ctx_future
    if future.done() and not future.cancelled() and future.exception() is None:
      ctx = future.result()
      try:
        ctx.ws.transport.abort()
        # Detaches the connection and fails its pending replies; typed_core leaves the
        # exc_info parameters unannotated.
        await conn.conn.close(ctx)  # pyright: ignore[reportUnknownMemberType]
      except Exception as exc:
        logger.warning('Closing the KuCoin trade WebSocket failed: %r', exc)

  async def place(
    self,
    line: Line,
    *,
    ws: Callable[[], Awaitable[Frame[Data]]],
    rest: Callable[[], Awaitable[Data]],
  ) -> Data:
    """Send one placement over the socket when it is ready, else over REST.

    Raises:
      Unacknowledged: The frame may have been sent, but no reply came. It is never
        re-sent.
    """
    if (conn := await self.opened(line)) is not None:
      try:
        return stamped(await self.reply(ws, deadline=PLACE_DEADLINE))
      except NetworkError as exc:
        await self.drop(conn)
        raise Unacknowledged(*exc.args) from exc
    else:
      return await self.call(rest)

  async def cancel(
    self,
    line: Line,
    *,
    ws: Callable[[], Awaitable[Frame[Data]]],
    rest: Callable[[], Awaitable[Data]],
  ) -> Data:
    """Send one cancel over the socket when it is ready, else over REST.

    A cancel that may have been sent without a reply is sent again over REST: cancelling
    twice is harmless, and a second cancel of a cancelled order answers that it is gone.
    """
    if (conn := await self.opened(line)) is not None:
      try:
        return stamped(await self.reply(ws, deadline=CANCEL_DEADLINE))
      except NetworkError as exc:
        logger.warning(
          'KuCoin %s WebSocket cancel unanswered, resending over REST: %r', line, exc
        )
        await self.drop(conn)
    return await self.call(rest)

  @asynccontextmanager
  async def closing(self) -> AsyncIterator[None]:
    """On exit, stop background connects; the typed client closes the connections
    themselves."""
    try:
      yield
    finally:
      tasks = [t for t in self.opening.values() if not t.done()]
      for task in tasks:
        task.cancel()
      await asyncio.gather(*tasks, return_exceptions=True)
      self.opening.clear()
