"""The Market objects, spot and perpetual; market ids are Pacifica's symbols."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid4
import logging

from typing_extensions import (
  Any,
  AsyncContextManager,
  AsyncIterable,
  ClassVar,
  Sequence,
)
from typed_pacifica.schemas import InstrumentType
from tribulnation.sdk.core import OverflowPolicy, PaginatedResponse
from tribulnation.sdk.market import (
  Book,
  Candle,
  CandleInterval,
  Fees,
  FundingPayment,
  FundingRate,
  Market,
  NextFunding,
  Order,
  OrderResponse,
  OrderState,
  PerpCollateral,
  PerpMarket,
  PerpPosition,
  Rules,
  Settings,
  SpotBalances,
  SpotMarket,
  SpotRules,
  Trade,
)
from tribulnation.sdk.util import inactive_fill, wait_final

from ..core import CACHED, COLLATERAL
from . import account, books, history, orders
from .common import Public, parse_next_funding

log = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class NativeMarket(Public, Market):
  """What spot and perpetual markets share."""

  symbol: str
  """Pacifica's symbol, case-sensitive (`BTC`, `kBONK`, `SOL-USDC`)."""
  KIND: ClassVar[InstrumentType]
  """What Pacifica calls its kind of market."""
  CANDLE_INTERVALS = history.CANDLE_INTERVALS

  @property
  def market_id(self) -> str:
    """Pacifica's symbol."""
    return self.symbol

  def reduce_only(self, settings: Settings) -> bool:
    """Whether `settings` ask for a reduce-only order.

    Raises:
      ValueError: They are not Pacifica's, or the market does not take them.
    """
    return orders.reduce_only(settings)

  async def depth(self, *, levels: int | None = None, settings: Settings = {}) -> Book:
    """The REST book, at most 10 levels per side.

    Args:
      levels: Keep at most this many levels per side.
      settings: Unused: Pacifica has no depth settings.
    """
    return await books.depth(self.shared, self.symbol, levels=levels)

  def depth_stream(
    self,
    *,
    levels: int | None = None,
    queue_size: int = 1,
    overflow: OverflowPolicy = 'latest',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Book]]:
    """The book as it changes, at most 10 levels per side, whole in every message.
    Consumers of one market share a single upstream.

    `levels=1` reads the `bbo` channel instead, sent on every change of the best bid or
    ask. It sends nothing on subscribe, so the first book waits for a change.

    Args:
      levels: Keep at most this many levels per side.
      queue_size: Books buffered for this subscriber.
      overflow: What to do when the buffer is full.
      settings: Unused: Pacifica has no depth settings.
    """
    return books.depth_stream(
      self.shared, self.symbol, levels=levels, queue_size=queue_size, overflow=overflow
    )

  async def rules(self, *, refetch: bool = False) -> Rules:
    """Price and size steps, the minimum order value, and the fees of the lowest tier.

    Pacifica's largest order is in USD, so `max_order_size` stays in `details`, as do
    the leverage cap and whether the market only takes isolated positions.
    """
    m = await self.shared.market(self.symbol, self.KIND, refetch=refetch)
    tiers = await self.shared.reads.read(
      ('fee_levels',),
      lambda: self.shared.call(self.shared.client.markets.fee_levels),
      ttl=None if refetch else CACHED,
    )
    standard = min(tiers, key=lambda tier: tier['level'])
    return Rules(
      fee_asset=COLLATERAL,
      tick_size=m['tick_size'],
      step_size=m['lot_size'],
      min_value=m['min_order_size'],
      fixed_min_price=m['min_tick'] or None,
      fixed_max_price=m['max_tick'] or None,
      fees=Fees.symmetric(
        maker=standard['maker_fee_rate'], taker=standard['taker_fee_rate']
      ),
      api='orderbook' in m.get('execution_modes', ['orderbook']),
      details=m,
    )

  async def fees(self, *, refetch: bool = False) -> Fees:
    """The account's maker and taker rates, the same in every market."""
    return await account.fees(self.shared)

  def candles(
    self, interval: CandleInterval, start: datetime, end: datetime
  ) -> PaginatedResponse[Candle]:
    """Trade candles opening in `[start, end)`, oldest first, with base volume only."""
    self.check_candles(interval, start, end)
    return PaginatedResponse(
      history.candles(self.shared, self.symbol, interval, start, end)
    )

  async def query_order(self, id: str) -> OrderState | None:
    """Look an order up by id, open or closed. Pacifica answers for any account's order
    and does not say whose it is. `None` right after placing does not prove there is no
    order: Pacifica repeats an unknown answer for up to about 10 s."""
    return await orders.query_order(self.shared, self.symbol, id)

  async def open_orders(self) -> Sequence[OrderState]:
    """The account's resting limit orders in the market."""
    return await orders.open_orders(self.shared, self.symbol)

  def random_client_order_id(self) -> str:
    """A random UUID, the only form Pacifica takes."""
    return str(uuid4())

  async def place_order(
    self, order: Order, *, settings: Settings = {}, confirm: timedelta | None = None
  ) -> OrderResponse:
    """Sign and send an order: `LIMIT` rests until cancelled, `POST_ONLY` never takes,
    `MARKET` is an immediate-or-cancel limit at `price`.

    Pacifica accepts a `POST_ONLY` order that would take, then rejects it, so it raises
    nothing: `query_order` shows it inactive and unfilled.
    `settings={'pacifica': {'reduce_only': True}}` makes it reduce-only, on perpetuals.

    Raises:
      AuthError: The client has no private key.
      OrderRejected: Pacifica refused the order: nothing rests.
      BadRequest: The client order id was already used, so the earlier order may rest;
        or the order is invalid and was not sent.
      ApiError: The outcome is unknown: this order may rest.
      ValueError: The settings are not Pacifica's, or the market does not take them.
    """
    response = await orders.place_order(
      self.shared, self.symbol, order, reduce_only=self.reduce_only(settings)
    )
    return await wait_final(response, lambda: inactive_fill(self, response.id), confirm)

  async def replace_order(
    self, id: str, order: Order, *, settings: Settings = {}
  ) -> OrderResponse:
    """Cancel, then place. Settings the market does not take raise `ValueError` before
    the cancel, so the resting order stays."""
    self.reduce_only(settings)
    return await super().replace_order(id, order, settings=settings)

  async def cancel_order(self, id: str, *, settings: Settings = {}) -> Any:
    """Cancel by id.

    Raises:
      OrderNotFound: The order is not open.
    """
    return await orders.cancel_order(self.shared, self.symbol, id)

  async def cancel_open_orders(self, *, settings: Settings = {}) -> Any:
    """Cancel every open order of the account in the market, in one request: stop,
    take-profit and TWAP orders included."""
    return await orders.cancel_open_orders(self.shared, self.symbol)

  def trades_history(self, start: datetime, end: datetime) -> PaginatedResponse[Trade]:
    """The account's fills, newest first. Fees are in USDC, a spot buy's in the asset
    bought."""
    return PaginatedResponse(
      history.trades_history(self.shared, self.symbol, self.KIND, start, end)
    )

  def trades_stream(
    self,
    *,
    queue_size: int = 1000,
    overflow: OverflowPolicy = 'fail',
    settings: Settings = {},
  ) -> AsyncContextManager[AsyncIterable[Trade]]:
    """The account's new fills on this market, from the one stream every market of the
    account shares. An address is enough. A spot buy's fee is worked out from the USD fee
    the stream sends."""
    return history.trades_stream(
      self.shared, self.symbol, queue_size=queue_size, overflow=overflow
    )


@dataclass(frozen=True, kw_only=True)
class PacificaSpotMarket(NativeMarket, SpotMarket):
  """A spot market against USDC. Pacifica lends USDC by itself: a buy can spend more than
  the account's USDC when it has spot collateral, which leaves a negative balance."""

  KIND = 'spot'
  COMPOSES_MARGIN: ClassVar[bool] = True

  @property
  def exchange_id(self) -> str:
    """The spot exchange."""
    return 'spot'

  def reduce_only(self, settings: Settings) -> bool:
    """Always false.

    Raises:
      ValueError: The settings are not Pacifica's, or ask for a reduce-only order.
    """
    if super().reduce_only(settings):
      raise ValueError('Pacifica spot orders cannot be reduce-only')
    return False

  async def rules(self, *, refetch: bool = False) -> SpotRules:
    """As a perpetual's, with the pair's assets. `fee_asset` is `None`: a buy pays its fee
    in the asset bought, a sell in USDC."""
    rules = replace(await super().rules(refetch=refetch), fee_asset=None)
    m = await self.shared.market(self.symbol, self.KIND)
    return SpotRules(**vars(rules), base=m['base_asset'], quote=COLLATERAL)

  async def balances(self, *, ttl: timedelta | None = None) -> SpotBalances:
    """The account's balances of both assets. `free` leaves out what resting spot orders
    hold, and is at most the USDC held and what Pacifica lets the account spend."""
    m = await self.shared.market(self.symbol, self.KIND)
    base, quote = await account.balances(
      self.shared, m['base_asset'], COLLATERAL, ttl=ttl
    )
    return SpotBalances(base=base, quote=quote)

  async def margin_balances(self, *, ttl: timedelta | None) -> SpotBalances:
    """The balances, the free base without deposits Pacifica holds back.

    Raises:
      NotSupported: Spot assets back the account's positions, orders or loan.
    """
    m = await self.shared.market(self.symbol, self.KIND)
    base, quote = await account.margin_balances(self.shared, m['base_asset'], ttl=ttl)
    return SpotBalances(base=base, quote=quote)


@dataclass(frozen=True, kw_only=True)
class PacificaPerpMarket(NativeMarket, PerpMarket):
  """A USDC-margined perpetual market, on the account's cross margin."""

  KIND = 'perpetual'

  @property
  def exchange_id(self) -> str:
    """The perpetual exchange."""
    return 'perp'

  async def perp_position(self, *, ttl: timedelta | None = None) -> PerpPosition:
    """The signed position, its entry price and Pacifica's liquidation estimate."""
    return await account.perp_position(self.shared, self.symbol, ttl=ttl)

  async def perp_collateral(self, *, ttl: timedelta | None = None) -> PerpCollateral:
    """The account's one cross bucket, whatever the market.

    Raises:
      NotImplementedError: The account holds an isolated position.
    """
    return await account.collateral(self.shared, ttl=ttl)

  async def collateral_id(self) -> str:
    """USDC's spot collateral id, `<account_id>:spot:USDC`, for every market: the USDC
    spot buys spend is what margins the perpetuals (ADR 0051)."""
    return f'{self.account_id}:spot:{COLLATERAL}'

  async def leverage(self, *, ttl: timedelta | None = None) -> Decimal:
    """The account's leverage on the market: its setting, else the market maximum."""
    return await account.leverage(self.shared, self.symbol, ttl=ttl)

  async def set_leverage(self, leverage: Decimal):
    """Set the account's leverage on the market, leaving the margin mode alone.

    Raises:
      ValueError: `leverage` is not a positive whole number, or is above the market's
        maximum.
      AuthError: The client has no private key.
      BadRequest: Pacifica refused it: it cannot go down while a position is open.
    """
    await account.set_leverage(self.shared, self.symbol, leverage)
    log.info('%s: leverage set to %s', self.id, leverage)

  async def index(self, *, settings: Settings = {}) -> Decimal:
    """The market's oracle price."""
    return (await self.shared.prices(ttl=None))[self.symbol]['oracle']

  async def next_funding(self, *, ttl: timedelta | None = None) -> NextFunding:
    """Pacifica's estimate for the current hour, positive when longs pay, and the full
    hour it is paid at."""
    return parse_next_funding((await self.shared.prices(ttl=ttl))[self.symbol])

  def funding_rates(
    self, start: datetime | None = None, end: datetime | None = None
  ) -> PaginatedResponse[FundingRate]:
    """Paid hourly rates, newest first, with inclusive bounds."""
    return PaginatedResponse(
      history.funding_rates(self.shared, self.symbol, start, end)
    )

  def funding_payments(
    self, start: datetime, end: datetime
  ) -> PaginatedResponse[FundingPayment]:
    """The account's hourly funding on the market, inclusive bounds, positive when
    received, in USDC. Reads as many pages as the whole account's funding."""
    return PaginatedResponse(
      history.funding_payments(self.shared, self.symbol, start, end)
    )
