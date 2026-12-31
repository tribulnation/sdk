from functools import cached_property
from typing_extensions import (
  Any,
  AsyncContextManager,
  Awaitable,
  Callable,
  Iterable,
  Literal,
  TypeVar,
  TypedDict,
)
from dataclasses import dataclass, field
import asyncio

from tribulnation.sdk.core import ManagedResource, SDK, Subscription, OverflowPolicy
from tribulnation.sdk.market import Book

from typed_mexc import MEXC
from typed_mexc.spot.http.market.exchange_info import SymbolInfo
from typed_mexc.schemas import ContractSpec
from typed_mexc.spot.streams.core.proto import PrivateDealsV3Api

from tribulnation.mexc.core.exc import wrap_exceptions

SpotInfo = SymbolInfo
T = TypeVar('T')


class Meta(TypedDict):
  info: SpotInfo


@dataclass(kw_only=True)
class Shared(SDK):
  client: MEXC
  validate: bool = True
  recv_window: int | None = None
  account_id: str | None = None
  """Root SDK account key; `None` when built directly, reporting `'mexc'` instead."""

  spot_markets: dict[str, SpotInfo] | None = None
  perp_markets: dict[str, ContractSpec] | None = None
  my_trades_subscription: Subscription[PrivateDealsV3Api] | None = None
  depth_subscriptions: dict[str, Subscription[Book]] = field(
    default_factory=dict[str, Subscription[Book]]
  )
  ticker_subscriptions: dict[str, Subscription[Book]] = field(
    default_factory=dict[str, Subscription[Book]]
  )
  """One shared best bid/offer upstream per symbol, for one-level streams."""

  _markets_lock: asyncio.Lock = field(
    default_factory=asyncio.Lock, init=False, repr=False
  )
  _perp_markets_lock: asyncio.Lock = field(
    default_factory=asyncio.Lock, init=False, repr=False
  )

  @classmethod
  def new(
    cls,
    api_key: str | None = None,
    api_secret: str | None = None,
    *,
    validate: bool = True,
    recv_window: int | None = None,
    account_id: str | None = None,
  ):
    """Build the shared state around a fresh authenticated client."""
    import os

    api_key = api_key or os.environ.get('MEXC_API_KEY') or ''
    api_secret = api_secret or os.environ.get('MEXC_API_SECRET') or ''
    client = MEXC.new(api_key=api_key, api_secret=api_secret, validate=validate)
    return cls(
      client=client,
      validate=validate,
      recv_window=recv_window,
      account_id=account_id,
    )

  @classmethod
  def public(cls, *, validate: bool = True, account_id: str | None = None):
    """Build the shared state around a fresh credential-free client."""
    client = MEXC.new(public=True, validate=validate)
    return cls(client=client, validate=validate, account_id=account_id)

  @cached_property
  def client_resource(self) -> ManagedResource[object]:
    """Own client with the venue's entry and cleanup policies."""
    return ManagedResource(
      resource=self.client,
      wrap_enter=wrap_exceptions,
      wrap_exit=wrap_exceptions,
    )

  def resources(self) -> Iterable[AsyncContextManager[object]]:
    """Own the typed client's lazy HTTP and WebSocket transports."""
    yield self.client_resource

  @wrap_exceptions
  async def load_markets(self, *, refetch: bool = False) -> dict[str, SpotInfo]:
    if not refetch and self.spot_markets is not None:
      return self.spot_markets
    async with self._markets_lock:
      if not refetch and self.spot_markets is not None:
        return self.spot_markets
      info = await self.client.spot.http.market.exchange_info(validate=self.validate)
      markets = {
        market['symbol']: market for market in info['symbols'] if 'symbol' in market
      }
      self.spot_markets = markets
      return self.spot_markets

  @wrap_exceptions
  async def load_perp_markets(
    self, *, refetch: bool = False
  ) -> dict[str, ContractSpec]:
    """Cache linear contract metadata; API trading permission does not gate public data."""
    if not refetch and self.perp_markets is not None:
      return self.perp_markets
    async with self._perp_markets_lock:
      if not refetch and self.perp_markets is not None:
        return self.perp_markets
      response = await self.client.futures.http.market.contract_info(
        validate=self.validate
      )
      rows = response.get('data')
      if not isinstance(rows, list):
        raise ValueError('MEXC contract listing did not return a list')
      self.perp_markets = {
        row['symbol']: row for row in rows if row['settleCoin'] == row['quoteCoin']
      }
      return self.perp_markets

  def depth_subscription(self, symbol: str):
    if symbol not in self.depth_subscriptions:

      @wrap_exceptions
      async def subscribe():
        # Local import avoids a circular import (depth.py imports MarketMixin).
        from .depth import reconstruct_books

        stream = await self.client.spot.streams.market.depth_updates('10ms', symbol)
        # Reconstruct the book once here so the shared subscription fans out
        # full snapshots rather than raw diffs.
        return reconstruct_books(self.client, symbol, stream), stream.unsubscribe

      self.depth_subscriptions[symbol] = Subscription.of(subscribe)
    return self.depth_subscriptions[symbol]

  def ticker_subscription(self, symbol: str) -> Subscription[Book]:
    """The symbol's shared `bookTicker` batch feed, the fastest best bid/offer."""
    if symbol not in self.ticker_subscriptions:

      @wrap_exceptions
      async def subscribe():
        # Local import avoids a circular import (depth.py imports MarketMixin).
        from .depth import ticker_books

        stream = await self.client.spot.streams.market.book_ticker_batch(symbol)
        return ticker_books(stream), stream.unsubscribe

      self.ticker_subscriptions[symbol] = Subscription.of(subscribe)
    return self.ticker_subscriptions[symbol]

  def my_trades_sub(self) -> Subscription[PrivateDealsV3Api]:
    if self.my_trades_subscription is None:

      @wrap_exceptions
      async def subscribe():
        stream = await self.client.spot.streams.user.trades()
        return stream.stream, stream.unsubscribe

      self.my_trades_subscription = Subscription.of(subscribe)
    return self.my_trades_subscription


@dataclass(frozen=True)
class SharedMixin(SDK):
  shared: Shared

  @SDK.method
  @wrap_exceptions
  async def call_mexc(self, fn: Callable[[], Awaitable[T]]) -> T:
    """Translate one MEXC request so retry middleware can retry a single page."""
    return await fn()

  @classmethod
  def new(
    cls,
    api_key: str | None = None,
    api_secret: str | None = None,
    *,
    validate: bool = True,
    recv_window: int | None = None,
    account_id: str | None = None,
  ):
    """Build a market surface around a fresh authenticated client."""
    return cls(
      shared=Shared.new(
        api_key=api_key,
        api_secret=api_secret,
        validate=validate,
        recv_window=recv_window,
        account_id=account_id,
      )
    )

  @classmethod
  def public(cls, *, validate: bool = True, account_id: str | None = None):
    """Build a market surface around a fresh credential-free client."""
    return cls(shared=Shared.public(validate=validate, account_id=account_id))

  @property
  def venue_id(self) -> Literal['mexc']:
    """The venue identifier."""
    return 'mexc'

  @property
  def account_id(self) -> str:
    """Root SDK account key this object was opened under, else `venue_id`."""
    return self.shared.account_id or self.venue_id

  @property
  def client(self) -> MEXC:
    return self.shared.client

  def resources(self) -> Iterable[AsyncContextManager[Any]]:
    yield from super().resources()
    yield self.shared


@dataclass(kw_only=True, frozen=True)
class ExchangeMixin(SharedMixin): ...


@dataclass(kw_only=True, frozen=True)
class MarketMixin(ExchangeMixin):
  meta: Meta

  @property
  def info(self) -> SpotInfo:
    return self.meta['info']

  @property
  def instrument(self) -> str:
    symbol = self.info.get('symbol')
    if symbol is None:
      raise ValueError('MEXC spot market metadata is missing symbol')
    return symbol

  def subscribe_depth(
    self, *, queue_size: int = 1, overflow: OverflowPolicy = 'latest'
  ):
    return self.shared.depth_subscription(self.instrument).subscribe(
      queue_size=queue_size, overflow=overflow
    )

  def subscribe_ticker(
    self, *, queue_size: int = 1, overflow: OverflowPolicy = 'latest'
  ):
    """Subscribe to this market's shared best bid/offer."""
    return self.shared.ticker_subscription(self.instrument).subscribe(
      queue_size=queue_size, overflow=overflow
    )

  def subscribe_my_trades(
    self, *, queue_size: int = 1000, overflow: OverflowPolicy = 'fail'
  ):
    return self.shared.my_trades_sub().subscribe(
      queue_size=queue_size, overflow=overflow
    )
